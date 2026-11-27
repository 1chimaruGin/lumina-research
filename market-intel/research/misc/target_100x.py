#!/usr/bin/env python3
"""
$100 -> $10,000 in 3 months. What that requires, and what the system delivers.

    python target_100x.py

100x in 90 days is +5.25% compounded EVERY day, or +42.5% every week for
thirteen weeks. This prices that against the measured return distribution of the
selector's actual picks rather than against its hit rate, because a hit rate
says nothing about size: 31% of picks reaching +50% is compatible with a very
wide range of outcomes depending on what the other 69% do.

Method: take the top-3 picks per day from the forward-scored data, measure the
REAL 7-day return of each (not the label, the return), then Monte-Carlo 90 days
of trading by resampling those actual outcomes. Leverage is swept, with
liquidation modelled, so the answer accounts for the fact that the leverage
needed to reach 100x is also the leverage that ends the account.

No assumption is made that the future resembles the sample. It is the most
favourable honest assumption available, which is the point: if the target is out
of reach even when tomorrow is drawn from a period the model did well in, it is
out of reach.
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

TARGET, DAYS_H, HOLD = 100.0, 90, 7
print("=" * 66)
print("WHAT THE TARGET REQUIRES")
print("=" * 66)
print(f"  $100 -> $10,000 in 3 months = {TARGET:.0f}x in {DAYS_H} days")
print(f"  compounded daily   : {100*(TARGET**(1/DAYS_H)-1):+.2f}% EVERY day")
print(f"  compounded weekly  : {100*(TARGET**(1/13)-1):+.1f}% every week for 13 weeks")
print(f"  compounded monthly : {100*(TARGET**(1/3)-1):+.0f}% every month")

S = pd.read_parquet(OUT_DIR / "forward_retrain_scored.parquet")
picks = S.sort_values("_p", ascending=False).groupby("dayi").head(3).copy()
print(f"\n  selector's forward picks: {len(picks)} over "
      f"{picks['dayi'].nunique()} days, hit rate "
      f"{picks['Y'].mean()*100:.1f}% (base {S['Y'].mean()*100:.2f}%)")

# real 7-day returns of those picks
cache = {}
rets, mdd = [], []
TPS = [0.20, 0.30, 0.50, 1.00]
tp_ret = {t: [] for t in TPS}
tp_dd = {t: [] for t in TPS}
for sym, g in picks.groupby("symbol"):
    if sym not in cache:
        if len(cache) >= 15:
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
    for e in g["entry_i"].to_numpy():
        e = int(e); H = HOLD * 1440
        if e + H >= len(d):
            continue
        en = O[e]
        if not np.isfinite(en) or en <= 0:
            continue
        hi = HI[e:e + H]; lo = LO[e:e + H]
        # Buy-and-hold to the 7-day close, AND the same path with a take-profit.
        # The label is "the high touched +50%", which a hold-to-close strategy
        # does not capture: these coins spike and give it back. Measuring the
        # label's value requires actually exiting at the target.
        rets.append(CL[e + H - 1] / en - 1.0)
        mdd.append(lo.min() / en - 1.0)
        for tp in TPS:
            up = (hi >= en * (1 + tp))
            if up.any():
                j = int(np.argmax(up))
                tp_ret[tp].append(tp)
                tp_dd[tp].append(lo[:j + 1].min() / en - 1.0)
            else:
                tp_ret[tp].append(CL[e + H - 1] / en - 1.0)
                tp_dd[tp].append(lo.min() / en - 1.0)
r = np.array(rets); worst = np.array(mdd)
print(f"\n{'='*66}\nWHAT THE PICKS ACTUALLY RETURN (7-day hold, no leverage)\n{'='*66}")
print(f"  n={len(r)}   mean {r.mean()*100:+.2f}%   median {np.median(r)*100:+.2f}%")
print(f"  win rate {100*(r>0).mean():.0f}%   "
      f"p10 {np.percentile(r,10)*100:+.0f}%   p90 {np.percentile(r,90)*100:+.0f}%")
print(f"  worst drawdown during the hold: median {np.median(worst)*100:.0f}%, "
      f"p10 {np.percentile(worst,10)*100:.0f}%")
print(f"\n  WITH A TAKE-PROFIT (exit the moment the target is touched):")
print(f"    {'TP':<8}{'mean 7d':>10}{'median':>10}{'win%':>7}{'per day':>10}")
best_tp, best_mean = None, -9
for tp in TPS:
    a = np.array(tp_ret[tp])
    pd_ = (1 + a.mean()) ** (1 / HOLD) - 1
    print(f"    +{tp:<7.0%}{a.mean()*100:>9.2f}%{np.median(a)*100:>9.2f}%"
          f"{100*(a>0).mean():>6.0f}%{pd_*100:>9.3f}%")
    if a.mean() > best_mean:
        best_tp, best_mean = tp, a.mean()
print(f"\n  best take-profit: +{best_tp:.0%} -> mean {best_mean*100:+.2f}% per 7d")
r = np.array(tp_ret[best_tp]); worst = np.array(tp_dd[best_tp])
per_day = (1 + r.mean()) ** (1 / HOLD) - 1
print(f"\n  mean 7-day return {r.mean()*100:+.2f}% = {per_day*100:+.3f}% per day")
print(f"  target needs {100*(TARGET**(1/DAYS_H)-1):+.2f}% per day -> "
      f"the gap is {(TARGET**(1/DAYS_H)-1)/max(per_day,1e-9):.0f}x")

print(f"\n{'='*66}\nMONTE CARLO: 90 days, 3 concurrent positions, 5,000 runs\n{'='*66}")
rng = np.random.default_rng(7)
COST = 2 * (4.5 + 25.0) / 10_000.0
print(f"  {'lev':<6}{'stake':>7}{'median $':>11}{'p90 $':>10}{'P(>=10k)':>10}"
      f"{'P(ruin)':>9}{'P(>=2x)':>9}")
rows = []
for lev in (1, 2, 3, 5, 10, 20):
    liq = 1.0 / lev - 0.01 if lev > 1 else 9.9
    for frac in (0.20, 0.33, 0.50, 1.00):
        fin = np.empty(5000)
        for k in range(5000):
            bal = 100.0
            for _ in range(DAYS_H // HOLD):          # ~12 sequential 7d rounds
                idx = rng.integers(0, len(r), 3)
                pnl = 0.0
                for j in idx:
                    stake = bal * frac / 3
                    gross = -liq if worst[j] <= -liq else r[j]
                    pnl += max(stake * lev * (gross - COST), -stake)
                bal += pnl
                if bal <= 1.0:
                    bal = 0.0
                    break
            fin[k] = bal
        rows.append({"lev": lev, "frac": frac, "med": np.median(fin),
                     "p90": np.percentile(fin, 90),
                     "hit": 100*(fin >= 10000).mean(),
                     "ruin": 100*(fin <= 1).mean(),
                     "dbl": 100*(fin >= 200).mean()})
        x = rows[-1]
        print(f"  {lev}x{'':<4}{frac:>6.0%}{x['med']:>11,.0f}{x['p90']:>10,.0f}"
              f"{x['hit']:>9.1f}%{x['ruin']:>8.1f}%{x['dbl']:>8.1f}%")
R = pd.DataFrame(rows)
R.to_csv(OUT_DIR / "target_100x.csv", index=False)
best = R.sort_values("hit", ascending=False).iloc[0]
print(f"\n  best chance of hitting $10,000: {best['lev']:.0f}x at "
      f"{best['frac']:.0%} stake -> {best['hit']:.1f}%")
print(f"  ...but that same setting wipes out {best['ruin']:.0f}% of the time "
      f"and its MEDIAN outcome is ${best['med']:,.0f}")
safe = R[R["ruin"] < 5].sort_values("med", ascending=False)
if len(safe):
    b = safe.iloc[0]
    print(f"\n  best outcome with under 5% ruin risk: {b['lev']:.0f}x at "
          f"{b['frac']:.0%} -> median ${b['med']:,.0f}, "
          f"P(>=$10k) {b['hit']:.1f}%, P(double) {b['dbl']:.0f}%")
print(f"\n-> {OUT_DIR / 'target_100x.csv'}")
