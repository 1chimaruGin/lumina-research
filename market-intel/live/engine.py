"""
Detection, scoring and outcome tracking — one Detector per exchange.

Every minute, a few seconds after it closes, each symbol's newest bar is checked
against the spike rule (both readings >= 50x, dollar volume above that exchange's
floor). A qualifying spike is scored with the month's model and written to the
database; its Peak after, Worst before/after peak and +24h are then recomputed
from the bars every minute until 24 hours after entry.

The model was trained on Binance. Scores on other exchanges are stored with
untested = 1: Bybit, OKX and Hyperliquid candles carry no trade count or
taker-buy volume, so three of its inputs are blank there.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor

import joblib
import numpy as np
import pandas as pd

from . import featurize
from . import calib
from .common import (AFTER, DAY_MS, MA_N, MIN, THR, TIER_HI, VENUE_FLOOR, Bars, VenueBars,
                     _db_lock, db, now_ms, outcome)
from .model import (FLOW_BUDGET, HERE, MODELS, build, build_big,
                    build_big7, training_rows)
from .model_hl import VENUE as HL_VENUE
from .model_hl import build as build_hl
from .model_hl import ensure_columns as hl_ensure_columns

log = logging.getLogger("live.engine")
POOL = ThreadPoolExecutor(6)


def cutoff() -> float:
    """The call cut-off chosen by the user (live/config.json), not the model's own."""
    return float(json.loads((HERE / "config.json").read_text())["cutoff"])


class Engine:
    """Shared pieces: database, models, status, the Binance spot list."""

    def __init__(self):
        self.db = db()
        calib.ensure_columns(self.db)
        hl_ensure_columns(self.db)
        self.ref = calib.Reference(self.db)
        self.status: dict = {"started": time.time()}
        self.models: dict[str, dict] = {}
        self.spot: set[str] = set()
        self.detectors: dict[str, "Detector"] = {}
        self.spike_hooks = []            # async callables(venue, symbol, ts) for LIVE spikes
        self.model_lock = asyncio.Lock()

    @property
    def bars(self):                      # Binance bars (research + older callers)
        return self.detectors["binance"].bars

    @property
    def symbols(self):
        return self.detectors["binance"].symbols if "binance" in self.detectors else []

    def model_for(self, ts):
        month = pd.Timestamp(ts, unit="ms").strftime("%Y-%m")
        if month not in self.models:
            f = MODELS / f"model_{month}.joblib"
            if not f.exists():
                log.info("building model for %s", month)
                build(month)
            self.models[month] = joblib.load(f)
        return self.models[month]

    def big7_for(self, ts):
        """The parallel 7-day size model. Separate bundle, separate threshold;
        it never touches the frozen 24h tier."""
        month = pd.Timestamp(ts, unit="ms").strftime("%Y-%m")
        key = "big7:" + month
        if key not in self.models:
            f = MODELS / f"big7_{month}.joblib"
            if not f.exists():
                log.info("building 7d size model for %s", month)
                build_big7(month)
            self.models[key] = joblib.load(f)
        return self.models[key]

    def hl_for(self, ts):
        """The hyperliquid SHADOW model. Scored and stored beside the pooled
        model; it feeds no decision -- see live/model_hl.py for why it is not a
        replacement. Returns None whenever the artifact is missing or there is
        not enough hyperliquid history yet, and the caller carries on."""
        month = pd.Timestamp(ts, unit="ms").strftime("%Y-%m")
        key = "hl:" + month
        if key not in self.models:
            f = MODELS / f"hl_{month}.joblib"
            if not f.exists():
                log.info("building hyperliquid shadow model for %s", month)
                build_hl(month)
            self.models[key] = joblib.load(f) if f.exists() else None
        return self.models[key]

    def big_for(self, ts):
        """The size model: predicts how far the spike runs, not whether it
        clears +5%. Carries the distribution of earlier months' scores so a
        live score becomes a percentile immediately."""
        month = pd.Timestamp(ts, unit="ms").strftime("%Y-%m")
        key = "big:" + month
        if key not in self.models:
            f = MODELS / f"big_{month}.joblib"
            if not f.exists():
                log.info("building size model for %s", month)
                build_big(month)
            self.models[key] = joblib.load(f)
        return self.models[key]


class Detector:
    def __init__(self, engine: Engine, venue: str, symbols: list[str], coin_of: dict[str, str]):
        self.e = engine
        self.venue = venue
        self.bars = Bars() if venue == "binance" else VenueBars(venue)
        self.symbols = symbols
        self.coin_of = coin_of
        self.floor = VENUE_FLOOR[venue]
        self.pool_ts = np.zeros(0, dtype=np.int64)
        self.pool_sym = np.zeros(0, dtype=object)
        self.ready = False
        self.last_done = now_ms()//MIN*MIN - MIN

    # ------------------------------------------------------------ pool --
    def load_pool(self):
        with _db_lock:
            L = pd.read_sql("select ts, symbol from spikes where venue = ?", self.e.db,
                            params=(self.venue,))
        if self.venue == "binance":
            L = pd.concat([training_rows()[["ts", "symbol"]], L])
        L = L.drop_duplicates().sort_values("ts")
        self.pool_ts = L.ts.to_numpy(np.int64)
        self.pool_sym = L.symbol.to_numpy(object)

    def add_pool(self, rows):
        if not rows:
            return
        ts = np.concatenate([self.pool_ts, np.array([r[0] for r in rows], np.int64)])
        sy = np.concatenate([self.pool_sym, np.array([r[1] for r in rows], object)])
        o = np.argsort(ts, kind="stable")
        self.pool_ts, self.pool_sym = ts[o], sy[o]

    # ------------------------------------------------------------ scoring --
    def score(self, sym, ts):
        d = self.bars.get(sym, ts - (31*1440 + 15)*MIN, ts)
        if d.empty or int(d.ts.iloc[-1]) != ts:
            return None
        first = self.bars.store_bounds(sym)[0] or int(d.ts.iloc[0])
        coin = self.coin_of.get(sym, sym)
        f = featurize.per_symbol(d, len(d) - 1, first, f"{coin}USDT" in self.e.spot)
        if f is None:
            return {"features": None, "score": None}
        # scored on less than the full 30 days: the long-window features are
        # NaN, so the score is defined but built on thinner evidence
        short = int(featurize.short_history(d, len(d) - 1))
        prev = self.pool_ts[(self.pool_sym == sym) & (self.pool_ts < ts)]
        f.update(featurize.market(ts, self.pool_ts, sym, self.pool_sym,
                                  int(prev[-1]) if len(prev) else None))
        m = self.e.model_for(ts)
        x = pd.DataFrame([f])[m["features"]].astype(float)
        sc = float(m["model"].predict_proba(x)[:, 1][0])
        cut = cutoff()
        out = {"features": f, "score": sc, "call": int(sc >= cut), "thr": cut,
               "model": m["month"]}

        # The size model runs beside it: raw predicted log-peak, and where that
        # sits against earlier months (0.99 = the top 1% it has ever scored).
        b = self.e.big_for(ts)
        xb = pd.DataFrame([f])[b["features"]].astype(float)
        sb = float(b["model"].predict(xb)[0])
        lo = float(b["q25"].predict(xb)[0]) if "q25" in b else None
        hi = float(b["q75"].predict(xb)[0]) if "q75" in b else None
        dist = b["dist"]
        pct = float(np.searchsorted(dist, sb)/len(dist)) if len(dist) else None
        tier2 = None
        if pct is not None:
            if pct >= b["big_q"]:
                tier2 = "big"                       # the monster watch
            elif b["thr_flow"] is not None and sb >= b["thr_flow"] \
                    and self.day_flow(ts) < FLOW_BUDGET:
                tier2 = "flow"                      # the everyday budget tier
        # the displayed percentile, recomputed against the last 30 days of
        # live scores. tier2 above stays on the frozen training `dist`.
        day = pd.Timestamp(ts, unit="ms").strftime("%Y-%m-%d")
        out.update({"score_big": sb, "pct": pct, "tier2": tier2,
                    "pct_live": self.e.ref.pct("score_big", day, sb),
                    "short_hist": short, "pred_lo": lo, "pred_hi": hi})

        # the 7-day score, alongside and independent
        try:
            b7 = self.e.big7_for(ts)
            s7 = float(b7["model"].predict(
                pd.DataFrame([f])[b7["features"]].astype(float))[0])
            d7 = b7["dist"]
            p7 = float(np.searchsorted(d7, s7)/len(d7)) if len(d7) else None
            out.update({"score_7d": s7, "pct_7d": p7,
                        "pct7_live": self.e.ref.pct("score_7d", day, s7),
                        "tier_7d": "big" if (p7 is not None and p7 >= b7["big_q"]) else None})
        except Exception as e:                                  # noqa: BLE001
            log.warning("7d score unavailable: %s", e)

        # The hyperliquid shadow model, on hyperliquid only. Recorded beside
        # the pooled score and deliberately absent from `call`, `tier` and
        # `tier2`: it lost to pooled on 18 days of walk-forward (AUC 0.594 vs
        # 0.671, no EV comparison clearing zero), so it runs to earn fresh
        # out-of-sample evidence, not to trade. Its features are a subset --
        # four of the pooled model's inputs arrive blank on this venue.
        if self.venue == HL_VENUE:
            try:
                h = self.e.hl_for(ts)
                if h is not None:
                    xh = pd.DataFrame([f])[h["features"]].astype(float)
                    sh = float(h["model"].predict(xh)[0])
                    dh = h["dist"]
                    out.update({
                        "score_hl": sh,
                        "pct_hl": (float(np.searchsorted(dh, sh)/len(dh))
                                   if len(dh) else None)})
            except Exception as e:                              # noqa: BLE001
                log.warning("hyperliquid shadow score unavailable: %s", e)

        return out

    def day_flow(self, ts):
        """How many budget-tier picks this venue has already taken today."""
        day = pd.Timestamp(ts, unit="ms").strftime("%Y-%m-%d")
        with _db_lock:
            n = self.e.db.execute(
                "select count(*) from spikes where venue = ? and date = ? "
                "and tier2 = 'flow'", (self.venue, day)).fetchone()[0]
        return int(n)

    def write(self, sym, ts, r5, r1, qv, sc, backfill):
        d = self.bars.get(sym, ts - MIN, ts + (AFTER + 3)*MIN)
        oc = outcome(d, ts) or {}
        f = sc.get("features") if sc else None
        row = {
            "venue": self.venue, "symbol": sym, "ts": ts, "coin": self.coin_of.get(sym, sym),
            "date": pd.Timestamp(ts, unit="ms").strftime("%Y-%m-%d"),
            "r5": r5, "r1": r1, "qv": qv,
            "spike_hi": oc.get("spike_hi"), "spike_cl": oc.get("spike_cl"),
            "tier": 100 if (r5 >= TIER_HI and r1 >= TIER_HI) else 50,
            "features": json.dumps(f) if f else None,
            "score": sc.get("score") if sc else None, "call": sc.get("call") if sc else None,
            "thr": sc.get("thr") if sc else None, "model": sc.get("model") if sc else None,
            "entry": oc.get("entry"), "max_gain": oc.get("max_gain"), "min_draw": oc.get("min_draw"),
            "worst_pre": oc.get("worst_pre"), "worst_post": oc.get("worst_post"),
            "peak_min": oc.get("peak_min"), "end_ret": oc.get("end_ret"), "bars": oc.get("bars", 0),
            "final": oc.get("final", 0), "backfill": int(backfill), "detected_at": now_ms(),
            "untested": int(self.venue != "binance"),
            "score_big": sc.get("score_big") if sc else None,
            "pct": sc.get("pct") if sc else None,
            "tier2": sc.get("tier2") if sc else None,
            "short_hist": sc.get("short_hist") if sc else None,
            "pred_lo": sc.get("pred_lo") if sc else None,
            "pred_hi": sc.get("pred_hi") if sc else None,
            "score_7d": sc.get("score_7d") if sc else None,
            "pct_7d": sc.get("pct_7d") if sc else None,
            "tier_7d": sc.get("tier_7d") if sc else None,
            "pct_live": sc.get("pct_live") if sc else None,
            "pct7_live": sc.get("pct7_live") if sc else None,
            "score_hl": sc.get("score_hl") if sc else None,
            "pct_hl": sc.get("pct_hl") if sc else None}
        cols = ",".join(row)
        with _db_lock:
            self.e.db.execute(f"insert or ignore into spikes({cols}) values({','.join('?'*len(row))})",
                              list(row.values()))
            self.e.db.commit()

    # ------------------------------------------------------------ detection --
    def detect_frame(self, d, a, b):
        if len(d) < MA_N + 2:
            return []
        v = d.volume.to_numpy(float)
        s = pd.Series(v)
        prev = s.shift(1).to_numpy()
        ma = s.shift(1).rolling(MA_N, min_periods=MA_N).mean().to_numpy()
        with np.errstate(divide="ignore", invalid="ignore"):
            r5 = np.where(prev > 0, v/prev, np.nan)
            r1 = np.where(ma > 0, v/ma, np.nan)
        qv = d.quote_volume.to_numpy(float)
        ts = d.ts.to_numpy()
        ok = (ts >= a) & (ts <= b) & (r5 >= THR) & (r1 >= THR) & (qv >= self.floor)
        ok = np.nan_to_num(ok, nan=0).astype(bool)
        return [(int(ts[i]), float(r5[i]), float(r1[i]), float(qv[i])) for i in np.flatnonzero(ok)]

    async def backfill(self, days=7):
        loop = asyncio.get_running_loop()
        start = (now_ms()//DAY_MS - (days - 1))*DAY_MS
        end = now_ms()//MIN*MIN - MIN
        found = []
        for sym in self.symbols:
            d = await loop.run_in_executor(POOL, self.bars.get, sym, start - 15*MIN, end)
            found += [(sym,) + x for x in self.detect_frame(d, start, end)]
        with _db_lock:
            have = {(r[0], r[1]) for r in self.e.db.execute(
                "select symbol, ts from spikes where venue = ?", (self.venue,))}
        found = [f for f in found if (f[0], f[1]) not in have]
        self.add_pool([(f[1], f[0]) for f in found])
        for sym, ts, r5, r1, qv in sorted(found, key=lambda x: x[1]):
            sc = await loop.run_in_executor(POOL, self.score, sym, ts)
            await loop.run_in_executor(POOL, self.write, sym, ts, r5, r1, qv, sc, True)
        self.e.status[f"backfill_{self.venue}"] = f"done ({len(found)} new)"
        log.info("%s backfill done: %d spikes over %d days", self.venue, len(found), days)

    async def tick(self):
        """Called a few seconds after every minute closes."""
        if not self.ready:
            return
        loop = asyncio.get_running_loop()
        T = now_ms()//MIN*MIN - MIN
        for t in range(self.last_done + MIN, T + MIN, MIN):
            await self.process_minute(t, loop)
        self.last_done = T

    async def process_minute(self, T, loop):
        # the scan builds a frame per symbol on aster/hyperliquid (~1 s a minute); on the
        # event loop that froze the page and every websocket, so it runs on POOL
        new = await loop.run_in_executor(POOL, self.scan_minute, T)
        self.e.status[f"last_minute_{self.venue}"] = T
        if new:
            self.add_pool([(x[1], x[0]) for x in new])
            for sym, ts, r5, r1, qv in new:
                sc = await loop.run_in_executor(POOL, self.score, sym, ts)
                await loop.run_in_executor(POOL, self.write, sym, ts, r5, r1, qv, sc, False)
                for hook in self.e.spike_hooks:
                    try:
                        await hook(self.venue, sym, ts)
                    except Exception:                          # noqa: BLE001
                        log.exception("spike hook failed")
                log.info("SPIKE %s %s %s r5=%.0f r1=%.0f $%.0f score=%s call=%s", self.venue, sym,
                         pd.Timestamp(ts, unit="ms"), r5, r1, qv,
                         None if not sc else round(sc.get("score") or 0, 3),
                         None if not sc else sc.get("call"))
        await loop.run_in_executor(POOL, self.update_open)

    def scan_minute(self, T) -> list:
        """(sym, T, r5, r1, qv) for every symbol whose minute T is a spike."""
        new = []
        zero_fill = self.venue in ("aster", "hyperliquid")
        for sym in list(self.symbols):
            if zero_fill:
                d = self.bars.get(sym, T - MA_N*MIN, T)
                if d.empty or int(d.ts.iloc[-1]) != T or len(d) < MA_N + 1:
                    continue
                vols = d.volume.to_numpy(float)[-(MA_N + 1):]
                qv = float(d.quote_volume.iloc[-1])
            else:
                if self.bars.minute(sym, T) is None:
                    continue
                vols = []
                for k in range(MA_N, -1, -1):
                    r = self.bars.minute(sym, T - k*MIN)
                    vols.append(r[5] if r else np.nan)
                vols = np.array(vols)
                if np.isnan(vols).any():
                    continue
                qv = self.bars.minute(sym, T)[6]
            v, prev, ma = vols[-1], vols[-2], vols[:-1].mean()
            r5 = v/prev if prev > 0 else np.nan
            r1 = v/ma if ma > 0 else np.nan
            if r5 >= THR and r1 >= THR and qv >= self.floor:
                new.append((sym, T, float(r5), float(r1), float(qv)))
        return new

    def update_open(self):
        with _db_lock:
            rows = self.e.db.execute("select symbol, ts from spikes where final = 0 and venue = ?",
                                     (self.venue,)).fetchall()
        for sym, ts in rows:
            d = self.bars.get(sym, ts - MIN, ts + (AFTER + 3)*MIN)
            oc = outcome(d, ts)
            if not oc or oc.get("entry") is None:
                continue
            with _db_lock:
                self.e.db.execute("""update spikes set spike_hi=?, spike_cl=?, entry=?, max_gain=?,
                    min_draw=?, worst_pre=?, worst_post=?, peak_min=?, end_ret=?, bars=?, final=?
                    where venue=? and symbol=? and ts=?""",
                    (oc["spike_hi"], oc["spike_cl"], oc["entry"], oc.get("max_gain"),
                     oc.get("min_draw"), oc.get("worst_pre"), oc.get("worst_post"),
                     oc.get("peak_min"), oc.get("end_ret"), oc["bars"], oc["final"],
                     self.venue, sym, ts))
        with _db_lock:
            self.e.db.commit()


async def minute_loop(engine: Engine):
    while True:
        nxt = (now_ms()//MIN + 1)*MIN + 4_000
        await asyncio.sleep(max(0.5, (nxt - now_ms())/1000))
        for det in list(engine.detectors.values()):
            try:
                await det.tick()
            except Exception:                                  # noqa: BLE001
                log.exception("%s minute failed", det.venue)


# ---------------------------------------------------------------- Binance bars --
async def binance_gap_fill(det: Detector, s, pacer):
    """From the end of the history STORE (not the newest bar held — the live stream
    adds the current minute within seconds and would hide the whole gap)."""
    from . import binance
    end = now_ms()//MIN*MIN - MIN
    for k, sym in enumerate(det.symbols, 1):
        a = det.bars.store_bounds(sym)[1]
        a = (a + MIN) if a else end - 32*DAY_MS
        if a > end:
            continue
        for r in await binance.klines_range(s, pacer, sym, a, end):
            det.bars.add(sym, r)
        if k % 50 == 0:
            det.e.status["gap_fill_binance"] = f"{k}/{len(det.symbols)}"
    det.e.status["gap_fill_binance"] = "done"


def grade_7d(engine) -> int:
    """Fill in the 7-day watch for every spike, using the detector's OWN bars.

    This has to live inside the app. The standalone script read the parquet
    store, which lags by a day because binance_flush only writes bars older
    than yesterday -- so the newest spikes, the ones on screen, were exactly
    the ones it could not grade. det.bars sees memory plus store.

    Open windows get the peak SO FAR (final_7d = 0); only a window that has
    actually elapsed is marked final.
    """
    from .grade7 import COLS, ensure_columns
    with _db_lock:
        ensure_columns(engine.db)
        rows = engine.db.execute(
            "select rowid, venue, symbol, ts from spikes "
            "where ts <= ? and (final_7d is null or final_7d = 0) order by ts",
            (now_ms() - 3*MIN,)).fetchall()
    out = []
    for rowid, venue, sym, ts in rows:
        det = engine.detectors.get(venue)
        if det is None:
            continue
        try:
            d = det.bars.get(sym, ts - MIN, ts + 7*DAY_MS + 5*MIN)
        except Exception:                                       # noqa: BLE001
            continue
        if d.empty:
            continue
        t = d.ts.to_numpy()
        j = int(np.searchsorted(t, ts))
        if j + 2 >= len(d) or t[j] != ts:
            continue
        hi, lo = d.high.to_numpy(float), d.low.to_numpy(float)
        entry = (hi[j + 1] + lo[j + 1])/2.0
        if entry <= 0:
            continue
        k = int(np.searchsorted(t, ts + 7*DAY_MS))
        sh, sl = hi[j + 2:k], lo[j + 2:k]
        if not len(sh):
            continue
        pk = int(np.argmax(sh))
        out.append((float(sh.max()/entry - 1),
                    float(sl[:pk + 1].min()/entry - 1),
                    float(sl[pk:].min()/entry - 1),
                    float((t[j + 2 + pk] - ts)/DAY_MS),
                    1 if now_ms() >= ts + 7*DAY_MS else 0,
                    rowid))
    if out:
        with _db_lock:
            engine.db.executemany(
                f"update spikes set {', '.join(f'{c}=?' for c in COLS)} "
                "where rowid=?", out)
            engine.db.commit()
    return len(out)


def binance_flush(det: Detector, cut: int | None = None) -> int:
    """Move Binance tail bars older than `cut` (default: yesterday 00:00 UTC, the daily
    job) into the history store. Returns the number of symbols written."""
    from vss import klines
    if cut is None:
        cut = (now_ms()//DAY_MS - 1)*DAY_MS
    n = 0
    for sym in list(det.bars.tail):
        with det.bars.lock:
            old = {t: r for t, r in det.bars.tail[sym].items() if t < cut}
        if not old:
            continue
        df = pd.DataFrame(list(old.values()), columns=["ts", "open", "high", "low", "close", "volume",
                                                       "quote_volume", "trades", "taker_buy_quote"])
        klines._merge_to_store("um", sym, df)
        det.bars.store_end.pop(sym, None)
        det.bars.store_start.pop(sym, None)
        with det.bars.lock:
            for t in old:
                det.bars.tail[sym].pop(t, None)
        n += 1
    log.info("flushed Binance tail into the history store (%d symbols)", n)
    return n
