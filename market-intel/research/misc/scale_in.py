#!/usr/bin/env python3
"""
Don't size the picks equally — add to the one that starts moving.

    python scale_in.py

The diagnosis is precise: the BEST of three daily picks gains +29.2% at the
median, the MEAN of the three is negative, and we cannot tell in advance which
is which. Equal weighting therefore pays for two losers to hold one winner.

But we do not have to decide at the open. The move takes hours — median 252
minutes from +10% to +30% — so the market reveals which pick is working while
there is still most of the run left. That turns an unknowable ex-ante choice
into an observable ex-post one.

The structure tested: open all three at a small probe size, and when one clears
a trigger, add a much larger tranche to THAT name only. Losers stay small;
the winner gets the capital. The cost is buying the add at a higher price, which
is exactly what the earlier flat +10%-entry test found to be expensive — so the
question is whether a small probe plus a late add beats either alone.

Probe and add sizes are expressed as fractions of the day's capital, and the
unspent remainder simply stays in cash, so nothing is levered implicitly.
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
from vss.config import OUT_DIR                                # noqa: E402

COST = 0.0059
S = pd.read_parquet(OUT_DIR / "pump30_scored.parquet")[["symbol", "day", "_p"]]
print("loading intraday paths for the daily top-3…", flush=True)
picks = S.sort_values("_p", ascending=False).groupby("day").head(3)
cache, byday = {}, {}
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
    for day, p in zip(g["day"].to_numpy(), g["_p"].to_numpy()):
        s0 = int(day)*86_400_000
        i0 = int(np.searchsorted(TS, s0)); i1 = int(np.searchsorted(TS, s0+86_400_000))
        if i1 - i0 < 1200:
            continue
        op = O[i0]
        if not np.isfinite(op) or op <= 0:
            continue
        byday.setdefault(int(day), []).append(
            (float(p), op, HI[i0:i1], LO[i0:i1], CL[i0:i1]))
days = {k: v for k, v in byday.items() if len(v) == 3}
print(f"{len(days)} days with all three paths\n", flush=True)


def leg(op, hi, lo, cl, start, entry, tp, sl):
    """Return of one leg entered at `entry` from minute `start`."""
    h, l, c = hi[start:], lo[start:], cl[start:]
    if len(h) < 3:
        return 0.0
    iu = np.argmax(h >= entry*(1+tp)) if (h >= entry*(1+tp)).any() else 10**9
    il = np.argmax(l <= entry*(1-sl)) if sl and (l <= entry*(1-sl)).any() else 10**9
    if il <= iu and il < 10**9:
        return -sl - COST
    if iu < 10**9:
        return tp - COST
    return c[-1]/entry - 1.0 - COST


def simulate(probe, add, trig, tp_probe, tp_add, sl):
    daily = []
    for day, legs in days.items():
        pnl = 0.0
        for p, op, hi, lo, cl in legs:
            up = hi/op - 1.0
            j = int(np.argmax(up >= trig)) if (up >= trig).any() else None
            pnl += probe * leg(op, hi, lo, cl, 0, op, tp_probe, sl)
            if j is not None and j < len(hi) - 3:
                pnl += add * leg(op, hi, lo, cl, j, op*(1+trig), tp_add, sl)
        daily.append(pnl)
    return np.array(daily)


print(f"{'probe':<7}{'add':<6}{'trig':<7}{'TP add':<8}{'stop':<7}"
      f"{'mean/day':>10}{'win%':>7}{'x per 30d':>12}")
rows = []
BASE = [(0.10, 0.90), (0.15, 0.85), (0.20, 0.80), (0.33, 0.67), (0.33, 0.0)]
for probe, add in BASE:
    for trig in (0.08, 0.12, 0.20):
        for tp_add, sl in ((0.30, 0.30), (0.50, 0.30), (0.30, 0.15)):
            if add == 0 and trig != 0.08:
                continue
            d = simulate(probe, add, trig, 0.30, tp_add, sl)
            m = d.mean()
            mult = (1+m)**30 if m > -1 else 0
            lab_add = f"{add:.0%}" if add else "none"
            print(f"  {probe:<6.0%}{lab_add:<6}{trig:<7.0%}{tp_add:<8.0%}"
                  f"{sl:<7.0%}{m*100:>9.2f}%{100*(d>0).mean():>6.0f}%"
                  f"{mult:>12.2f}x")
            rows.append({"probe": probe, "add": add, "trig": trig,
                         "tp_add": tp_add, "sl": sl, "mean": m*100,
                         "mult": mult})
R = pd.DataFrame(rows)
R.to_csv(OUT_DIR / "scale_in.csv", index=False)
b = R.sort_values("mult", ascending=False).iloc[0]
flat = R[(R.add == 0)]["mult"].max()
print(f"\nbest scale-in: probe {b['probe']:.0%} / add {b['add']:.0%} at "
      f"+{b['trig']:.0%}, TP +{b['tp_add']:.0%}, stop -{b['sl']:.0%}")
print(f"  {b['mean']:+.2f}%/day -> {b['mult']:.2f}x per 30 days")
print(f"  flat equal-weight best: {flat:.2f}x  -> scale-in adds "
      f"{b['mult']-flat:+.2f}x")
print(f"-> {OUT_DIR / 'scale_in.csv'}")
