#!/usr/bin/env python3
"""
Regenerate the data for the Spike Candles Explorer artifact.

    python research/pages/candles_explorer.py --check              # self-test vs the published page
    python research/pages/candles_explorer.py --thr 0.90 --out spike-candles-090.html

The explorer is a single HTML page whose only moving part is one line:
`const Q = [...]`, an array of calls, each carrying 1-minute bars from six hours
before the spike to 24 hours after. This script rebuilds that line and splices
it into the page template taken from the LAST PUBLISHED VERSION (the saved
read of the artifact), updating the prose that quotes the threshold and count.
The page design, CSS and JS are kept verbatim.

The previous generator was a heredoc and did not survive the session. Every
encoding below was recovered from the published page and verified against the
kline store bit-for-bit on its first record (LAB, 2026-07-13 12:28), which
`--check` repeats so a drift in the store or in this code is caught before a
publish rather than after.

Record schema, as the page's JS consumes it
  c      coin ("LAB")                     w   "MM-DD HH:MM" UTC
  ts     spike minute, ms                 s   score, 3 dp
  r5     5m ratio, int                    qv  spike-minute dollar volume, $K int
  lv     1 if the row came from live.db (page shows "· live"), else 0
  m0     -PRE: index 0 is minute -360; the spike is index 360; entry is +1
  o,h,l,k  open/high/low/close in BASIS POINTS relative to entry, where entry
           is the mid (high+low)/2 of the bar AFTER the spike -- the same entry
           the backtests use
  v      round(100 * base volume / max base volume in the record): a 0-100
         share, so the page's volume panel needs no scale. BASE volume, not
         quote -- quote mismatched 890 of 1802 bars.
  wb,pk,wa  [minute, bp]: worst low before the peak, the peak high, worst low
            after the peak, all over minutes +1..+1441 from entry
  cd     the six hours before the spike: rng6 = (maxH-minL)/entry %,
         ret6 = close[-1]/close[0]-1 %, pos = where close[-1] sat in that
         range %, vq = spike base volume / mean pre base volume (x),
         quiet = mean base volume of the last hour / mean of the six (x)

Where the calls come from
  Research rows: out/tpeak_bands.parquet, binance USDT perps, `pct` (the
  causal percentile) >= thr, through that table's last date.
  Live tail: live/live.db binance rows after that date, `pct_live` >= thr.
  The published page used exactly this union -- all 25 of its live-tail rows
  match pct_live to the digit and none match pct, so the frozen `pct` column
  is NOT what the page shows for recent calls.
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import argparse
import json
import re
import sqlite3

import numpy as np
import pandas as pd

from vss import klines
from vss.config import OUT_DIR

ROOT = _pl.Path(__file__).resolve().parents[2]
SCRATCH = _pl.Path("/tmp/claude-1000/-home-kyi-LuminaV2/babf28a0-8baa-4a52-bd5e-8493b01a23b5/scratchpad")
# the last published version of the page, saved by reading the artifact back
TEMPLATE = _pl.Path("/home/kyi/.claude/projects/-home-kyi-LuminaV2/"
                    "babf28a0-8baa-4a52-bd5e-8493b01a23b5/tool-results/"
                    "artifact-bbaadbd6-1791963463-ae15.html")
MIN = 60_000
PRE, AFTER = 360, 1441
N = PRE + 1 + AFTER                      # 1802 bars per call


def calls(thr: float, since_ms: int, hi: float | None = None) -> pd.DataFrame:
    """Research rows through the research table's last date, then live rows."""
    T = pd.read_parquet(OUT_DIR / "tpeak_bands.parquet",
                        columns=["symbol", "ts", "pct", "r5", "qv"])
    cut = int(T.ts.max()) + 1
    A = T[(T.pct >= thr) & (T.ts >= since_ms) & T.symbol.str.endswith("USDT")].copy()
    if hi is not None:                        # band: [thr, hi)
        A = A[A.pct < hi]
    A["lv"] = 0
    c = sqlite3.connect(ROOT / "live" / "live.db")
    B = pd.read_sql("select symbol, ts, pct_live as pct, r5, qv from spikes "
                    "where venue='binance' and final=1 and ts >= ? and pct_live >= ?"
                    + (" and pct_live < ?" if hi is not None else ""),
                    c, params=(cut, thr) + ((hi,) if hi is not None else ()))
    B["lv"] = 1
    U = pd.concat([A, B], ignore_index=True).sort_values("ts").reset_index(drop=True)
    # keyed on (symbol, ts): two coins spiking in the same minute is normal
    assert not U.duplicated(["symbol", "ts"]).any(), "a call appears in both research and live rows"
    return U


_cache: dict[str, pd.DataFrame] = {}


def bars(symbol: str) -> pd.DataFrame:
    if symbol not in _cache:
        _cache[symbol] = klines.load("um", symbol)
    return _cache[symbol]


def record(symbol: str, ts: int, s: float, r5: float, qv: float, lv: int) -> dict | None:
    d = bars(symbol)
    w = d[(d.ts >= ts - PRE*MIN) & (d.ts <= ts + AFTER*MIN)]
    if w.empty or not (w.ts == ts + MIN).any():
        return None
    # a contiguous minute grid: interior gaps are carried forward so index
    # arithmetic (m0) stays exact; a trailing gap is truncated, never invented
    grid = pd.DataFrame({"ts": ts + np.arange(-PRE, AFTER + 1)*MIN})
    w = grid.merge(w, on="ts", how="left")
    first, last = w.close.first_valid_index(), w.close.last_valid_index()
    if first is None or first > PRE:          # nothing stored at or before the spike
        return None
    # a LEADING gap (the store begins inside the six hours) is dropped and m0
    # moved to match -- the page's JS reads m0, so a shorter run-up renders
    # correctly. Forward-filling a head would invent flat bars that never traded.
    w = w.iloc[first:last + 1].reset_index(drop=True)
    sp = PRE - first                           # index of the spike minute
    w["close"] = w.close.ffill()
    for col in ("open", "high", "low"):
        w[col] = w[col].fillna(w.close)
    w["volume"] = w.volume.fillna(0.0)
    e = w.iloc[sp + 1]
    entry = (e.high + e.low)/2
    bp = lambda a: np.round((np.asarray(a, float)/entry - 1)*1e4).astype(int)   # noqa: E731
    vol = w.volume.to_numpy(float)
    v = np.round(100*vol/vol.max()).astype(int) if vol.max() > 0 else np.zeros(len(w), int)

    after = w.iloc[sp + 1:]
    hi, lo = after.high.to_numpy(float), after.low.to_numpy(float)
    pk = int(hi.argmax())
    wb = int(lo[:pk + 1].argmin())
    wa = int(lo[pk:].argmin()) + pk
    pre = w.iloc[:sp]
    mh, ml = pre.high.max(), pre.low.min()
    pv = pre.volume.to_numpy(float)
    cd = {"rng6": round(100*(mh - ml)/entry, 1),
          "ret6": round(100*(pre.close.iloc[-1]/pre.close.iloc[0] - 1), 1),
          "pos": int(round(100*(pre.close.iloc[-1] - ml)/(mh - ml))) if mh > ml else 50,
          "vq": round(float(vol[sp]/pv.mean()), 1) if pv.mean() > 0 else None,
          "quiet": round(float(pv[-60:].mean()/pv.mean()), 2) if pv.mean() > 0 else None}
    return {"c": symbol[:-4], "w": pd.Timestamp(ts, unit="ms").strftime("%m-%d %H:%M"),
            "ts": int(ts), "s": round(float(s), 3), "r5": int(round(r5)),
            "qv": int(round(qv/1000)), "lv": int(lv), "m0": -sp,
            "o": bp(w.open).tolist(), "h": bp(w.high).tolist(),
            "l": bp(w.low).tolist(), "k": bp(w.close).tolist(), "v": v.tolist(),
            "wb": [wb + 1, int(bp(lo[wb]))], "pk": [pk + 1, int(bp(hi[pk]))],
            "wa": [wa + 1, int(bp(lo[wa]))], "cd": cd, "n": len(w)}


def page_records(html: str) -> list[dict]:
    i = html.index("const Q = ") + len("const Q = ")
    return json.loads(html[i:html.index("];", i) + 1])


def check() -> int:
    """Rebuild the published page's first record and diff every field."""
    html = TEMPLATE.read_text(encoding="utf8")
    want = page_records(html)[0]
    T = pd.read_parquet(OUT_DIR / "tpeak_bands.parquet", columns=["symbol", "ts", "pct", "r5", "qv"])
    r = T[T.ts == want["ts"]].iloc[0]
    got = record(r.symbol, int(r.ts), r.pct, r.r5, r.qv, 0)
    got.pop("n")
    bad = [k for k in want if got.get(k) != want[k]]
    for k in bad:
        a, b = want[k], got.get(k)
        if isinstance(a, list) and len(a) > 8:
            print(f"  {k}: {sum(x != y for x, y in zip(a, b))} of {len(a)} differ")
        else:
            print(f"  {k}: page={a} rebuilt={b}")
    print("self-check:", "PASS -- every field of LAB reproduces" if not bad else f"FAIL on {bad}")
    return 0 if not bad else 1


def band_label(thr: float, hi: float | None) -> str:
    return f"{thr:.2f}\u2013{hi - 0.01:.2f}" if hi is not None else f"{thr:.2f}\u20131.00"


def prose(html: str, Q: list[dict], thr: float, since: pd.Timestamp,
          hi: float | None = None) -> str:
    n = len(Q)
    bpf = lambda x: x/100                                                   # noqa: E731
    stopped = lambda d, s: bpf(d["wb"][1]) <= s and d["wb"][0] <= d["pk"][0]   # noqa: E731
    win = [d for d in Q if not stopped(d, -5) and bpf(d["pk"][1]) >= 10]
    rest = [d for d in Q if d not in win]
    med = lambda L, k: float(np.median([d["cd"][k] for d in L if d["cd"].get(k) is not None]))  # noqa: E731
    html = html.replace(
        "Every Binance spike scoring 0.95 or above since 13 July",
        f"Every Binance spike scoring {f'between {thr:.2f} and {hi - 0.01:.2f}' if hi is not None else f'{thr:.2f} or above'} since {since:%-d %B}")
    html = html.replace("<h1>Spike candles, three months</h1>",
                        f"<h1>Spike candles, three months &middot; {band_label(thr, hi)}</h1>")
    html = html.replace("<title>Spike Candles Explorer</title>",
                        f"<title>Spike Candles {band_label(thr, hi)}</title>")
    html = re.sub(r"\d+ calls &middot; 1-minute bars", f"{n} calls &middot; 1-minute bars", html)
    old = html[html.index("<h3>What the run-up looks like, measured</h3>"):html.index("<h3>Already measured")]
    new = (f"<h3>What the run-up looks like, measured</h3>\n    "
           f"<p>Across these {n} calls ({len(win)} won on the &minus;5% rule) the pre-spike condition barely "
           f"separates winners from the rest: 6h range {med(win,'rng6'):.1f}% against {med(rest,'rng6'):.1f}%, "
           f"drift {med(win,'ret6'):+.1f}% against {med(rest,'ret6'):+.1f}%, position in range "
           f"{med(win,'pos'):.0f}% against {med(rest,'pos'):.0f}%, spike volume <b>{med(win,'vq'):.0f}&times;</b> "
           f"the six-hour average for winners against <b>{med(rest,'vq'):.0f}&times;</b> for the rest "
           f"(medians). Treat all of that as description, not signal: none of it is a tested rule.</p>\n    ")
    return html.replace(old, new)


def build(thr: float, out: str, hi: float | None = None) -> int:
    since = pd.Timestamp.utcnow().tz_localize(None).normalize() - pd.Timedelta(days=92)
    U = calls(thr, int(since.timestamp()*1000), hi)
    Q, skipped, short = [], [], []
    for r in U.itertuples(index=False):
        rec = record(r.symbol, int(r.ts), r.pct, r.r5, r.qv, int(r.lv))
        if rec is None:
            skipped.append((r.symbol, r.ts)); continue
        if rec["n"] < N:
            short.append((rec["c"], rec["w"], rec["n"], rec["m0"]))
        rec.pop("n")
        Q.append(rec)
    html = TEMPLATE.read_text(encoding="utf8")
    i = html.index("const Q = "); j = html.index("];", i) + 2
    html = html[:i] + "const Q = " + json.dumps(Q, separators=(",", ":")) + ";" + html[j:]
    html = prose(html, Q, thr, since, hi)
    p = SCRATCH / out
    p.write_text(html, encoding="utf8")
    print(f"{len(Q)} calls (research {int((U.lv==0).sum())}, live {int((U.lv==1).sum())}), "
          f"band {band_label(thr, hi)}, since {since:%Y-%m-%d}; skipped {len(skipped)}; "
          f"truncated at the tail {len(short)} {short[:4]}")
    print(f"wrote {p}  {p.stat().st_size/1e6:.2f} MB")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--thr", type=float, default=0.90)
    ap.add_argument("--hi", type=float, default=None, help="exclusive upper bound, e.g. 0.90 for the 0.85-0.89 band")
    ap.add_argument("--out", default="spike-candles-090.html")
    a = ap.parse_args()
    raise SystemExit(check() if a.check else build(a.thr, a.out, a.hi))
