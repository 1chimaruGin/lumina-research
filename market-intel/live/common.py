"""
Shared pieces for the live paper-trading app: database, bar access (history
store + live tail), spike definition, and the chart encoding the page draws.

Spike definition is the one the reports and the model use, unchanged:
  5m = volume / previous minute's volume      >= 50x
  1m = volume / average of the 10 before it   >= 50x
  dollar volume in the spike minute           >= $300,000
  not a stablecoin, not a top-50 coin by market cap
"""

from __future__ import annotations

import json
import logging
import sqlite3
import sys
import threading
import time
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from vss import klines                                         # noqa: E402

HERE = Path(__file__).resolve().parent
DB_PATH = HERE / "live.db"
LOG_DIR = HERE / "logs"
LOG_DIR.mkdir(exist_ok=True)

THR, MIN_QV, MA_N = 50.0, 300_000.0, 10
TIER_HI = 100.0
MIN = 60_000
DAY_MS = 86_400_000
AFTER = 24*60                      # outcome window, minutes
CHART_BEFORE, CHART_AFTER = 6*60, 24*60
COLS = ["ts", "open", "high", "low", "close", "volume", "quote_volume",
        "trades", "taker_buy_quote"]

log = logging.getLogger("live")


def setup_logging(name="live"):
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fh = logging.FileHandler(LOG_DIR / f"{name}.log")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    root.handlers = [fh, sh]


# ---------------------------------------------------------------- database --
SCHEMA = """
create table if not exists spikes(
  venue text, symbol text, ts integer, date text, coin text,
  r5 real, r1 real, qv real, spike_hi real, spike_cl real, tier integer,
  features text, score real, call integer, thr real, model text,
  entry real, max_gain real, min_draw real, worst_pre real, worst_post real,
  peak_min integer, end_ret real, bars integer default 0,
  final integer default 0, xv text, backfill integer default 0,
  detected_at integer, untested integer default 0,
  score_big real, pct real, tier2 text, pred_lo real, pred_hi real,
  score_7d real, pct_7d real, tier_7d text,
  pct_live real, pct7_live real,
  score_hl real, pct_hl real,
  primary key(venue, symbol, ts));
create index if not exists spikes_date on spikes(date);
create index if not exists spikes_open on spikes(final);
create table if not exists meta(k text primary key, v text);
"""
VENUE_FLOOR = {"binance": 300_000.0, "bybit": 300_000.0, "okx": 300_000.0,
               "aster": 100_000.0, "hyperliquid": 100_000.0}
_db_lock = threading.Lock()


def db() -> sqlite3.Connection:
    c = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    c.execute("pragma journal_mode=wal")
    c.executescript(SCHEMA)
    c.row_factory = sqlite3.Row
    return c


def meta_set(c, k, v):
    with _db_lock:
        c.execute("insert or replace into meta values(?,?)", (k, json.dumps(v)))
        c.commit()


# ------------------------------------------------------------------ bars --
class Bars:
    """History store (parquet, read-only here) + an in-memory live tail."""

    venue = "binance"

    def path(self, sym):
        return klines.store_path("um", sym)

    def __init__(self):
        self.tail: dict[str, dict[int, tuple]] = {}   # sym -> ts -> row tuple
        self.store_end: dict[str, int] = {}
        self.store_start: dict[str, int] = {}
        self.lock = threading.Lock()

    def store_bounds(self, sym):
        if sym not in self.store_end:
            p = self.path(sym)
            if not p.exists():
                self.store_start[sym] = self.store_end[sym] = 0
            else:
                md = pq.ParquetFile(p).metadata
                col = pq.ParquetFile(p).schema_arrow.get_field_index("ts")
                lo = min(md.row_group(i).column(col).statistics.min for i in range(md.num_row_groups))
                hi = max(md.row_group(i).column(col).statistics.max for i in range(md.num_row_groups))
                self.store_start[sym], self.store_end[sym] = int(lo), int(hi)
        return self.store_start[sym], self.store_end[sym]

    def add(self, sym, row):
        row = tuple(row)
        if len(row) == 7:                 # other exchanges: no trade count / taker-buy
            row = row + (np.nan, np.nan)
        with self.lock:
            self.tail.setdefault(sym, {})[int(row[0])] = row

    def last_ts(self, sym):
        t = self.tail.get(sym)
        return max(t) if t else self.store_bounds(sym)[1]

    def get(self, sym, a, b) -> pd.DataFrame:
        """Bars with a <= ts <= b, store then tail, de-duplicated, sorted."""
        frames = []
        s0, s1 = self.store_bounds(sym)
        if s1 and a <= s1:
            have = pq.ParquetFile(self.path(sym)).schema_arrow.names
            t = pq.read_table(self.path(sym), columns=[c for c in COLS if c in have],
                              filters=[("ts", ">=", a), ("ts", "<=", b)])
            if t.num_rows:
                frames.append(t.to_pandas())
        with self.lock:
            rows = [r for ts, r in self.tail.get(sym, {}).items() if a <= ts <= b]
        if rows:
            frames.append(pd.DataFrame(rows, columns=COLS))
        if not frames:
            return pd.DataFrame(columns=COLS)
        frames = [f if "trades" in f.columns else f.assign(trades=np.nan, taker_buy_quote=np.nan)
                  for f in frames]
        d = pd.concat(frames, ignore_index=True)[COLS]
        return (d.drop_duplicates("ts", keep="last").sort_values("ts")
                 .reset_index(drop=True).astype({c: float for c in COLS[1:]}))

    def minute(self, sym, ts):
        with self.lock:
            return self.tail.get(sym, {}).get(int(ts))


def ratios_at(vols: np.ndarray):
    """(r5, r1) for the LAST element of vols (needs 11 values)."""
    if len(vols) < 11:
        return np.nan, np.nan
    v, prev = vols[-1], vols[-2]
    ma = vols[-11:-1].mean()
    return (v/prev if prev > 0 else np.nan), (v/ma if ma > 0 else np.nan)


def outcome(d: pd.DataFrame, ts: int) -> dict | None:
    """Outcomes for the spike at ts, from the bars available so far.

    Identical to month_daily.py: entry = mid of the bar after the spike; the
    measured window starts at the bar after that and runs up to 24 hours.
    """
    t = d.ts.to_numpy()
    i = int(np.searchsorted(t, ts))
    if i >= len(t) or t[i] != ts:
        return None
    O, H, L, C = (d[c].to_numpy(float) for c in ("open", "high", "low", "close"))
    out = {"spike_hi": H[i]/O[i] - 1 if O[i] > 0 else None,
           "spike_cl": C[i]/O[i] - 1 if O[i] > 0 else None,
           "entry": None, "bars": 0, "final": 0}
    e = i + 1
    if e >= len(t) or t[e] != ts + MIN:
        return out
    en = (H[e] + L[e])/2
    out["entry"] = en
    m0 = e + 1
    j = min(m0 + AFTER, len(t))
    # only bars inside the 24h window count, even if later bars exist
    j = min(j, int(np.searchsorted(t, ts + 2*MIN + AFTER*MIN)))
    if j <= m0:
        return out
    sh, sl = H[m0:j], L[m0:j]
    pk = int(np.argmax(sh))
    out.update({"max_gain": float(sh.max()/en - 1), "min_draw": float(sl.min()/en - 1),
                "worst_pre": float(L[m0:m0+pk+1].min()/en - 1),
                "worst_post": float(L[m0+pk:j].min()/en - 1),
                "peak_min": pk + 1, "end_ret": float(C[j-1]/en - 1),
                "bars": int(j - m0)})
    # A window is finished when its 24 hours have ELAPSED, not when 1440 bars
    # have arrived. Counting bars meant a single missing minute -- a venue with
    # no trade that minute, or a seam between the parquet store and the live
    # tail -- left the row open forever: 285 rows were stuck at final=0, some of
    # them 20 days old, and every one of them was silently dropped from the
    # scoreboard because it filters on final=1. The data we have is all we are
    # ever going to get once the window has passed, so settle on time.
    out["final"] = int(t[-1] >= ts + (1 + AFTER)*MIN)
    return out


def encode_chart(d: pd.DataFrame, ts_spike: int, all_ts, sn=None) -> dict | None:
    """Same compact encoding as month_daily.candle_window, from a bar frame."""
    if d.empty:
        return None
    T = d.ts.to_numpy()
    i = int(np.searchsorted(T, ts_spike))
    lo = max(i - CHART_BEFORE, 0)
    hi = min(i + CHART_AFTER + 1, len(d))
    w = d.iloc[lo:hi]
    P = w[["open", "high", "low", "close"]].to_numpy(float)
    V = w["quote_volume"].to_numpy(float)
    base = float(np.nanmin(P))
    scale = max((float(np.nanmax(P)) - base)/9999.0, 1e-12)
    Tk = np.round((P - base)/scale).astype(int)
    o0 = int(Tk[0, 0])
    enc, prev = [], o0
    for (o, h, l, c), vv in zip(Tk, V):
        enc.append([int(o)-prev, int(h)-int(o), int(l)-int(o), int(c)-int(o), int(vv/100)])
        prev = int(c)
    si = i - lo
    m0 = si + 2
    H = w["high"].to_numpy(float); L = w["low"].to_numpy(float)
    j = min(m0 + AFTER, len(w))
    pk = m0 + int(np.argmax(H[m0:j])) if j > m0 else m0
    tr = m0 + int(np.argmin(L[m0:j])) if j > m0 else m0
    wpre = m0 + int(np.argmin(L[m0:pk+1])) if pk >= m0 and j > m0 else m0
    wpost = pk + int(np.argmin(L[pk:j])) if j > pk else pk
    marks = []
    for k, t in enumerate(sorted(all_ts or [ts_spike]), 1):
        idx = int(np.searchsorted(T, t)) - lo
        if 0 <= idx < len(w):
            marks.append([idx, k])
    return {"b": base, "s": scale, "o0": o0, "t0": int(T[lo]), "si": si,
            "pk": int(min(pk, len(w)-1)), "tr": int(min(tr, len(w)-1)),
            "en": int(len(w)-1), "wpre": int(min(wpre, len(w)-1)),
            "wpost": int(min(wpost, len(w)-1)), "mk": marks,
            "nm": len(all_ts or [ts_spike]), "sn": sn, "c": enc,
            "complete": bool(j - m0 >= AFTER)}


def now_ms() -> int:
    return int(time.time()*1000)


class VenueBars(Bars):
    """Same store + tail, for Bybit / OKX / Aster / Hyperliquid (data/klines/<venue>/)."""

    def __init__(self, venue):
        super().__init__()
        self.venue = venue

    def path(self, sym):
        from vss.config import DATA_DIR
        return DATA_DIR / "klines" / self.venue / f"{sym.replace('/', '_')}-1m.parquet"

    def get(self, sym, a, b):
        d = super().get(sym, a, b)
        if d.empty or self.venue not in ("aster", "hyperliquid"):
            return d
        # thin books skip minutes with no trades; insert them as zero-volume bars
        full = pd.DataFrame({"ts": np.arange(int(d.ts.iloc[0]), int(d.ts.iloc[-1]) + MIN, MIN)})
        d = full.merge(d, on="ts", how="left")
        d["close"] = d.close.ffill()
        for c in ("open", "high", "low"):
            d[c] = d[c].fillna(d.close)
        d[["volume", "quote_volume"]] = d[["volume", "quote_volume"]].fillna(0.0)
        return d

    def flush(self, before):
        """Write tail bars older than `before` into the store and drop them from memory."""
        n = 0
        for sym in list(self.tail):
            with self.lock:
                old = {t: r for t, r in self.tail[sym].items() if t < before}
            if not old:
                continue
            df = pd.DataFrame([r[:7] for r in old.values()], columns=COLS[:7])
            p = self.path(sym)
            p.parent.mkdir(parents=True, exist_ok=True)
            if p.exists():
                df = pd.concat([pd.read_parquet(p), df], ignore_index=True)
            df = df.drop_duplicates("ts", keep="last").sort_values("ts").reset_index(drop=True)
            tmp = p.with_suffix(".tmp")
            df.to_parquet(tmp, index=False)
            tmp.rename(p)
            self.store_end.pop(sym, None)
            self.store_start.pop(sym, None)
            with self.lock:
                for t in old:
                    self.tail[sym].pop(t, None)
            n += 1
        return n
