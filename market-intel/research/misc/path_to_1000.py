#!/usr/bin/env python3
"""
$100 -> $1,000 in 60 days: what leverage and sizing give a real chance?

    python path_to_1000.py

The exit search found that the same picks compound eight times faster when
exited fast: TP +20% with a -10% stop and a two-day maximum hold returns +0.72%
per trade and resolves in 0.42 days on average, which is +1.71% per day of
capital committed against +0.21% for the seven-day hold. Same skill, different
plumbing.

That is 2.77x in sixty days unleveraged. The target is 10x. This prices the gap.

The stop matters more than usual here. At -10% it sits INSIDE the liquidation
price for anything above roughly 9x, so beyond that the exchange closes the
position before the stop can, and the stop stops protecting. That boundary is
modelled explicitly rather than assumed away, which is why high leverage fails
here for a different reason than it did in the seven-day version.

Three trades a day, each sized as a fraction of the account, capital recycling
as positions resolve. 5,000 runs per cell.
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

TP, SL, MAXD = 0.20, 0.10, 2
COST = 2 * (4.5 + 25.0) / 10_000.0
TARGET, HORIZON = 1000.0, 60

S = pd.read_parquet(OUT_DIR / "forward_retrain_scored.parquet")
picks = S.sort_values("_p", ascending=False).groupby("dayi").head(3).copy()
paths, cache = [], {}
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
    O = d["open"].to_numpy(); HI = d["high"].to_numpy()
    LO = d["low"].to_numpy(); CL = d["close"].to_numpy()
    for e in g["entry_i"].to_numpy():
        e = int(e)
        if e + MAXD * 1440 >= len(d):
            continue
        en = O[e]
        if np.isfinite(en) and en > 0:
            paths.append((en, HI[e:e+MAXD*1440], LO[e:e+MAXD*1440],
                          CL[e:e+MAXD*1440]))

# Pre-resolve each pick at every leverage: the liquidation price moves with it,
# and below ~9x the -10% stop fires first, above it the exchange does.
def resolve(lev):
    liq = 1.0/lev - 0.01 if lev > 1 else 9.9
    stop = min(SL, liq)            # whichever comes first
    out = []
    for en, hi, lo, cl in paths:
        iu = np.argmax(hi >= en*(1+TP)) if (hi >= en*(1+TP)).any() else 10**9
        il = np.argmax(lo <= en*(1-stop)) if (lo <= en*(1-stop)).any() else 10**9
        if il <= iu and il < 10**9:
            out.append(-stop)
        elif iu < 10**9:
            out.append(TP)
        else:
            out.append(cl[-1]/en - 1.0)
    return np.array(out)


print(f"{len(paths)} picks | TP +{TP:.0%} / SL -{SL:.0%} / max hold {MAXD}d")
print(f"target ${TARGET:,.0f} from $100 in {HORIZON} days "
      f"= {100*((TARGET/100)**(1/HORIZON)-1):+.2f}%/day\n")

rng = np.random.default_rng(11)
print(f"  {'lev':<6}{'stake':>7}{'eff.stop':>10}{'median $':>11}{'p75 $':>9}"
      f"{'p90 $':>9}{'P(>=1k)':>9}{'P(ruin)':>9}{'P(>=2x)':>9}")
rows = []
for lev in (1, 2, 3, 5, 8, 10):
    r = resolve(lev)
    eff = min(SL, 1.0/lev - 0.01) if lev > 1 else SL
    for frac in (0.33, 0.50, 0.75, 1.00):
        fin = np.empty(5000)
        for k in range(5000):
            bal = 100.0
            for _ in range(HORIZON):
                idx = rng.integers(0, len(r), 3)
                stake = bal * frac / 3
                pnl = sum(max(stake * lev * (r[j] - COST), -stake) for j in idx)
                bal += pnl
                if bal <= 1.0:
                    bal = 0.0
                    break
            fin[k] = bal
        rows.append({"lev": lev, "frac": frac, "eff_stop": eff,
                     "med": np.median(fin), "p75": np.percentile(fin, 75),
                     "p90": np.percentile(fin, 90),
                     "hit": 100*(fin >= TARGET).mean(),
                     "ruin": 100*(fin <= 1).mean(),
                     "dbl": 100*(fin >= 200).mean()})
        x = rows[-1]
        print(f"  {lev}x{'':<4}{frac:>6.0%}{-eff:>9.0%}{x['med']:>11,.0f}"
              f"{x['p75']:>9,.0f}{x['p90']:>9,.0f}{x['hit']:>8.1f}%"
              f"{x['ruin']:>8.1f}%{x['dbl']:>8.1f}%")
R = pd.DataFrame(rows)
R.to_csv(OUT_DIR / "path_to_1000.csv", index=False)

ok = R[R["ruin"] <= 10].sort_values("hit", ascending=False)
print(f"\nBEST REALISTIC CELLS (ruin risk <= 10%)")
print(f"  {'lev':<6}{'stake':>7}{'median':>10}{'P(>=1k)':>10}{'P(>=2x)':>10}"
      f"{'P(ruin)':>10}")
for _, r in ok.head(5).iterrows():
    print(f"  {r['lev']:.0f}x{'':<4}{r['frac']:>6.0%}{r['med']:>10,.0f}"
          f"{r['hit']:>9.1f}%{r['dbl']:>9.1f}%{r['ruin']:>9.1f}%")
b = R.sort_values("hit", ascending=False).iloc[0]
print(f"\nhighest P(reach $1,000) anywhere: {b['hit']:.1f}% at {b['lev']:.0f}x / "
      f"{b['frac']:.0%}  (ruin {b['ruin']:.0f}%, median ${b['med']:,.0f})")
