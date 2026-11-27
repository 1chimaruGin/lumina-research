#!/usr/bin/env python3
"""
Enter DURING the move, not at the open. Does that fix the capture problem?

    python intraday_trigger.py

The daily model decides at the open and then eats the whole day's drawdown: at
p>=0.40, 56.9% of named days reach +30% but 66.7% touch -10% first. The stop is
inside the shakeout.

But these moves take hours — median 252 minutes from +10% to +30%. So there is a
second decision point the daily framing never uses: the moment the coin is
ALREADY up 10%. By then the morning dip has happened or it hasn't, and the
trade's downside is measured from a price that has proven itself.

Two things are measured:

  UNCONDITIONAL  across all coin-days, given the price reaches +10%, how often
                 does it go on to +30%? That is the base rate of the trigger
                 with no model at all.
  CONDITIONAL    the same, restricted to days the model flagged. If the model
                 adds to the trigger, the pair is worth more than either.

Then the trade from the +10% entry: target, stop measured from THAT price, and
the drawdown actually suffered. If the shakeout is mostly behind you, a tight
stop becomes usable again — and a tight stop is what makes leverage safe.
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

TRIG = 0.10
S = pd.read_parquet(OUT_DIR / "pump30_scored.parquet")[
    ["symbol", "day", "_p", "Y"]]
D = pd.read_parquet(DATA_DIR / "daily_panel.parquet")[
    ["symbol", "day", "open", "high", "low", "close"]]
J = D.merge(S, on=["symbol", "day"], how="left")
J["up10"] = (J["high"]/J["open"] - 1.0) >= TRIG
print(f"{len(J):,} coin-days | reach +10%: {J['up10'].mean()*100:.1f}% | "
      f"reach +30%: {J['Y'].fillna((J['high']/J['open']-1>=0.30)).mean()*100:.2f}%\n")

pool = J[J["up10"]].copy()
pool["y30"] = ((pool["high"]/pool["open"] - 1.0) >= 0.30).astype(float)
print("UNCONDITIONAL TRIGGER (no model): given +10% is reached that day,")
print(f"  P(also reaches +30%) = {pool['y30'].mean()*100:.1f}%  "
      f"on {len(pool):,} coin-days "
      f"({len(pool)/J['day'].nunique():.0f} per day)\n")

print("WITH THE MODEL ON TOP:")
print(f"  {'gate':<8}{'n':>7}{'/day':>7}{'P(+30% | +10%)':>17}")
for thr in (0.0, 0.10, 0.20, 0.30, 0.40):
    K = pool[pool["_p"].fillna(0) >= thr]
    if len(K) < 30:
        continue
    print(f"  {thr:<8.2f}{len(K):>7}{len(K)/J['day'].nunique():>7.1f}"
          f"{K['y30'].mean()*100:>16.1f}%")

# --- the actual trade from the +10% trigger --------------------------------
print("\nTRADE FROM THE +10% TRIGGER (entry at +10%, minute data)")
sample = pool[pool["_p"].fillna(0) >= 0.15]
sample = sample.sample(min(2500, len(sample)), random_state=5)
cache, rows = {}, []
for sym, g in sample.groupby("symbol"):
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
    for day, p in zip(g["day"].to_numpy(), g["_p"].fillna(0).to_numpy()):
        s0 = int(day)*86_400_000
        i0 = int(np.searchsorted(TS, s0)); i1 = int(np.searchsorted(TS, s0+86_400_000))
        if i1 - i0 < 1200:
            continue
        op = O[i0]
        if not np.isfinite(op) or op <= 0:
            continue
        hi = HI[i0:i1]; lo = LO[i0:i1]; cl = CL[i0:i1]
        trig = op*(1+TRIG)
        if not (hi >= trig).any():
            continue
        j = int(np.argmax(hi >= trig))
        h2, l2 = hi[j:], lo[j:]
        if len(h2) < 5:
            continue
        rows.append({"_p": p, "mae": l2.min()/trig - 1.0,
                     "mfe": h2.max()/trig - 1.0,
                     "close_ret": cl[-1]/trig - 1.0})
T = pd.DataFrame(rows)
print(f"  {len(T):,} triggered entries")
print(f"  drawdown AFTER entering at +10%: median {T['mae'].median()*100:.1f}%, "
      f"p25 {T['mae'].quantile(.25)*100:.1f}%")
print(f"    (compare: entering at the OPEN, median intraday low was much deeper)")
for sl in (0.05, 0.08, 0.10):
    print(f"    stopped at -{sl:.0%}: {(T['mae'] <= -sl).mean()*100:.0f}% of trades")

print(f"\n  {'TP':<7}{'SL':<7}{'n':>6}{'win%':>7}{'EV/trade':>10}{'max lev':>9}")
best = None
for tp in (0.10, 0.18, 0.30):
    for sl in (0.05, 0.08, 0.10):
        r = []
        for _, x in T.iterrows():
            if x["mae"] <= -sl and not (x["mfe"] >= tp and x["mae"] > -sl):
                r.append(-sl)
            elif x["mfe"] >= tp:
                r.append(tp)
            else:
                r.append(x["close_ret"])
        r = np.array(r) - 0.0059
        lev = int(1/sl) - 1
        print(f"  +{tp:<6.0%}-{sl:<6.0%}{len(r):>6}{100*(r>0).mean():>6.0f}%"
              f"{r.mean()*100:>9.2f}%{lev:>8}x")
        if best is None or r.mean() > best[0]:
            best = (r.mean(), tp, sl, lev, len(r))
ev, tp, sl, lev, n = best
per_day = len(T)/J["day"].nunique()
print(f"\n  best: TP +{tp:.0%} / SL -{sl:.0%} -> EV {ev*100:+.2f}%/trade, "
      f"up to ~{lev}x usable")
print(f"  ~{per_day:.1f} triggers/day at p>=0.15 = {per_day*30:.0f} trades/month")
m1 = (1+ev)**(per_day*30); mlev = (1+min(ev*lev, 0.9))**(per_day*30)
print(f"  1x -> {m1:.2f}x per month | {lev}x -> {mlev:.2f}x per month "
      f"(before ruin risk)")
