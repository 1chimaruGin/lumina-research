#!/usr/bin/env python3
"""
Last checks on the chosen configuration before it is written up as a result.

    python final_robust.py

Config: selector v2 set C, gate p>=0.50, 5x, +2% confirmation entry, TP +50%,
10% of equity per trade, at most 10 concurrent positions.

Four questions, each of which has killed a result in this project before:

  QUARTERS   is it one good quarter wearing a trend coat?
  COINS      70 trades came from 45 coins. If a handful carry everything, the
             sample is far smaller than it looks, so trades are resampled BY
             COIN rather than individually.
  COSTS      how much slippage can it absorb before it dies? These are thin
             names and 25bp is an assumption, not a measurement.
  ORDER      fixed-fraction compounding is order-independent in terminal value
             but not in drawdown, so the sequence is shuffled to see how deep
             the hole could have been.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from portfolio_v2 import resolve, run                         # noqa: E402
from vss.config import OUT_DIR                                # noqa: E402

LEV, TP, CONFIRM, DAYS, GATE, FRAC, MAXP = 5.0, 0.50, 0.02, 7, 0.50, 0.10, 10
CAP = 100.0
S = pd.read_parquet(OUT_DIR / "pipev2_C.parquet")
sel = S[S["_p"] >= GATE]
ev = resolve(sel, LEV, TP, CONFIRM, DAYS)
ev["q"] = pd.to_datetime(ev["t_in"], unit="ms", utc=True).dt.to_period("Q").astype(str)
cost = 2 * (4.5 + 25.0) / 10_000.0
yrs = (ev["t_out"].max() - ev["t_in"].min()) / 1000 / 86400 / 365.25
bal, taken, missed, dup, mdd, streak = run(ev, CAP, LEV, FRAC, cost, MAXP)
print(f"config: gate p>={GATE:.2f}, {LEV:g}x, +{CONFIRM:.0%} confirm, "
      f"TP +{TP:.0%}, {FRAC:.0%}/trade, max {MAXP} open")
print(f"headline: ${CAP:g} -> ${bal:,.0f} over {yrs:.1f}y | {taken} trades | "
      f"{ev['symbol'].nunique()} coins | maxDD {mdd:.0%}\n")

print("PER QUARTER")
for q, g in ev.groupby("q"):
    b, t, _, _, m, _ = run(g.reset_index(drop=True), CAP, LEV, FRAC, cost, MAXP)
    vc = g["res"].value_counts(normalize=True) * 100
    print(f"  {q}  n={len(g):>3}  TP {vc.get('TP',0):>5.1f}%  "
          f"LIQ {vc.get('LIQ',0):>5.1f}%  ${CAP:g}->${b:>9,.0f}  DD {m:>4.0%}")

rng = np.random.default_rng(7)
print("\nBOOTSTRAP BY COIN (resample coins, not trades — 500 draws)")
coins = ev["symbol"].unique()
fins = []
for _ in range(500):
    pick = rng.choice(coins, len(coins), replace=True)
    parts = [ev[ev.symbol == c] for c in pick]
    b, *_ = run(pd.concat(parts).sort_values("t_in").reset_index(drop=True),
                CAP, LEV, FRAC, cost, MAXP)
    fins.append(b)
f = np.array(fins)
print(f"  median ${np.median(f):,.0f}   5th ${np.percentile(f,5):,.0f}   "
      f"95th ${np.percentile(f,95):,.0f}")
print(f"  below starting capital: {(f < CAP).mean()*100:.0f}% of draws   "
      f"wiped out: {(f <= 1).mean()*100:.0f}%")

print("\nCOST SENSITIVITY (slippage per side)")
for slip in (10, 25, 50, 75, 100, 150, 200):
    c = 2 * (4.5 + slip) / 10_000.0
    b, *_ = run(ev, CAP, LEV, FRAC, c, MAXP)
    print(f"  {slip:>3}bp -> ${b:>10,.0f}")

print("\nORDER SENSITIVITY (shuffle sequence, 300 draws — affects drawdown)")
mdds = []
for _ in range(300):
    sh = ev.sample(frac=1.0, random_state=int(rng.integers(1e6)))
    sh = sh.assign(t_in=np.sort(ev["t_in"].to_numpy()))
    sh["t_out"] = sh["t_in"] + (ev["t_out"].to_numpy() - ev["t_in"].to_numpy())
    _, _, _, _, m, _ = run(sh.sort_values("t_in").reset_index(drop=True),
                           CAP, LEV, FRAC, cost, MAXP)
    mdds.append(m)
m = np.array(mdds)
print(f"  median maxDD {np.median(m)*100:.0f}%   "
      f"95th percentile {np.percentile(m,95)*100:.0f}%   worst {m.max()*100:.0f}%")
print(f"\n-> the drawdown you actually experience is a draw from that range")
