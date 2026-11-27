#!/usr/bin/env python3
"""
Hold all three picks and DON'T cap the upside. What does that actually earn?

    python portfolio_uncapped.py

Every money figure I produced capped gains at a fixed +30% take-profit while
leaving the downside open to a stop. On assets whose best days run +58%, +97%,
+169%, that is the wrong shape: it sells the winners early and keeps the losers
whole, which is how a real edge gets converted into a flat line.

The oracle bound says the raw material is there — the best coin of the day gains
a median of 74.5%, and the best of OUR top three gains 29.2%. So this re-prices
the same picks with exits that let a winner run:

    CLOSE        buy the open, sell the close, no target
    TRAIL x%     give back x% from the high before exiting
    TP LADDER    sell half at +30%, let the rest run to the close
    STOP only    a stop, no target at all

Equal weight across the three picks, so the number is what a portfolio earns —
not what the best of the three did, which is not investable.
"""

from __future__ import annotations

import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
warnings.filterwarnings("ignore")

from vss import klines                                        # noqa: E402
from vss.config import DATA_DIR, OUT_DIR                       # noqa: E402

COST = 0.0059
S = pd.read_parquet(OUT_DIR / "pump30_scored.parquet")[["symbol", "day", "_p"]]
picks = S.sort_values("_p", ascending=False).groupby("day").head(3)
print(f"{len(picks):,} picks over {picks['day'].nunique()} days\n", flush=True)

cache, rows = {}, []
for sym, g in picks.groupby("symbol"):
    if sym not in cache:
        if len(cache) >= 14:
            cache.pop(next(iter(cache)))
        try:
            cache[sym] = klines.load("um", sym)[["ts", "open", "high", "low", "close"]]
        except Exception:                                      # noqa: BLE001
            continue
    d = cache.get(sym)
    if d is None:
        continue
    TS = d["ts"].to_numpy(); O = d["open"].to_numpy()
    HI = d["high"].to_numpy(); LO = d["low"].to_numpy(); CL = d["close"].to_numpy()
    for day in g["day"].to_numpy():
        s0 = int(day)*86_400_000
        i0 = int(np.searchsorted(TS, s0)); i1 = int(np.searchsorted(TS, s0+86_400_000))
        if i1 - i0 < 1200:
            continue
        op = O[i0]
        if not np.isfinite(op) or op <= 0:
            continue
        rows.append({"day": int(day), "op": op, "hi": HI[i0:i1],
                     "lo": LO[i0:i1], "cl": CL[i0:i1]})
print(f"{len(rows):,} intraday paths\n", flush=True)


def exit_ret(r, mode, param, stop):
    op, hi, lo, cl = r["op"], r["hi"], r["lo"], r["cl"]
    up = hi/op - 1.0; dn = lo/op - 1.0
    istop = np.argmax(dn <= -stop) if stop and (dn <= -stop).any() else 10**9
    if mode == "close":
        return -stop if istop < 10**9 else cl[-1]/op - 1.0
    if mode == "trail":
        run = np.maximum.accumulate(hi)
        trg = run*(1 - param)
        itr = np.argmax(lo <= trg) if (lo <= trg).any() else 10**9
        # only arm the trail after the position is in profit
        armed = np.argmax(up >= 0.05) if (up >= 0.05).any() else 10**9
        itr = itr if itr > armed else (np.argmax((lo <= trg) &
              (np.arange(len(lo)) > armed)) if ((lo <= trg) &
              (np.arange(len(lo)) > armed)).any() else 10**9)
        i = min(itr, istop)
        if i >= 10**9:
            return cl[-1]/op - 1.0
        return -stop if istop <= itr else lo[i]/op - 1.0
    if mode == "ladder":
        ihit = np.argmax(up >= param) if (up >= param).any() else 10**9
        if istop < ihit:
            return -stop
        if ihit < 10**9:
            return 0.5*param + 0.5*(cl[-1]/op - 1.0)
        return cl[-1]/op - 1.0
    return np.nan


print(f"{'exit':<22}{'stop':<8}{'mean/day':>10}{'median':>9}{'win%':>7}"
      f"{'x per 30d':>12}")
out = []
CFG = [("close", 0, "sell at close"),
       ("trail", 0.15, "trail 15% from high"),
       ("trail", 0.25, "trail 25% from high"),
       ("trail", 0.40, "trail 40% from high"),
       ("ladder", 0.30, "half at +30%, rest run")]
for mode, param, lab in CFG:
    for stop in (0.20, 0.30, 0.50, 0.0):
        per = {}
        for r in rows:
            v = exit_ret(r, mode, param, stop) - COST
            per.setdefault(r["day"], []).append(v)
        daily = np.array([np.mean(v) for v in per.values()])
        m = daily.mean()
        mult = (1 + m)**30 if m > -1 else 0
        slab = f"-{stop:.0%}" if stop else "none"
        print(f"  {lab:<20}{slab:<8}{m*100:>9.2f}%{np.median(daily)*100:>8.2f}%"
              f"{100*(daily > 0).mean():>6.0f}%{mult:>12.2f}x")
        out.append({"exit": lab, "stop": stop, "mean": m*100,
                    "median": np.median(daily)*100, "mult": mult})
R = pd.DataFrame(out)
R.to_csv(OUT_DIR / "portfolio_uncapped.csv", index=False)
b = R.sort_values("mult", ascending=False).iloc[0]
print(f"\nBEST: {b['exit']}, stop "
      f"{'-'+format(b['stop'],'.0%') if b['stop'] else 'none'}")
print(f"  {b['mean']:+.2f}% per day equal-weight across 3 picks "
      f"-> {b['mult']:.2f}x per 30 days at 1x")
print(f"  $100 -> ${100*b['mult']:,.0f} in a month, unleveraged")
