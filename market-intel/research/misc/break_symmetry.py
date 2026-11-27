#!/usr/bin/env python3
"""
The model selects VOLATILITY. What, if anything, selects DIRECTION?

    python break_symmetry.py

At every confidence gate the ratio of wins to losses is the same 0.44. Raising
confidence produces more +30% days AND proportionally more -15% drawdowns. That
is the signature of a model predicting how far a coin will MOVE, not which way —
and it explains why every exit rule, stop width, entry timing and objective
tested has failed to convert a large lift into a positive expectancy.

Two things are measured:

  SYMMETRY   P(up 30%) and P(down 30%) by gate. If both rise together with
             confidence, the selection is directionless and no exit fixes it.
  BREAKERS   among the model's high-confidence (i.e. volatile) candidates, does
             ANY feature separate the ones that go up from the ones that go
             down? Taker-buy imbalance is the obvious candidate — it is the only
             feature here that is inherently signed — but everything available
             is tested the same way.

If a directional feature exists, it turns a 37x volatility lift into a tradeable
edge, because the volatility selection is already solved. If none does, the wall
is informational rather than methodological.
"""

from __future__ import annotations

import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
warnings.filterwarnings("ignore")

from vss.config import DATA_DIR, OUT_DIR                       # noqa: E402

S = pd.read_parquet(OUT_DIR / "intraday_scored.parquet")
S = S.dropna(subset=["gain", "draw", "ret_fwd"]).copy()
S["up30"] = (S["gain"] >= 0.30).astype(float)
S["dn30"] = (S["draw"] <= -0.30).astype(float)
S["up15"] = (S["gain"] >= 0.15).astype(float)
S["dn15"] = (S["draw"] <= -0.15).astype(float)
print(f"{len(S):,} scored decision points\n")

print("=" * 66)
print("1. IS THE SELECTION DIRECTIONAL?")
print("=" * 66)
print(f"  {'gate':<7}{'n':>9}{'P(up30)':>10}{'P(dn30)':>10}{'up/dn':>8}"
      f"{'P(up15)':>10}{'P(dn15)':>10}{'up/dn':>8}")
for thr in (0.0, 0.05, 0.10, 0.15, 0.20, 0.30):
    K = S[S["_p"] >= thr]
    if len(K) < 100:
        continue
    u, d = K["up30"].mean(), K["dn30"].mean()
    u15, d15 = K["up15"].mean(), K["dn15"].mean()
    print(f"  {thr:<7.2f}{len(K):>9,}{u*100:>9.2f}%{d*100:>9.2f}%"
          f"{u/max(d,1e-9):>8.2f}{u15*100:>9.2f}%{d15*100:>9.2f}%"
          f"{u15/max(d15,1e-9):>8.2f}")
print("\n  a flat up/dn column across gates = the model ranks MOVEMENT, not side")

print("\n" + "=" * 66)
print("2. WHAT SEPARATES UP FROM DOWN, AMONG VOLATILE CANDIDATES?")
print("=" * 66)
V = S[S["_p"] >= 0.15].copy()
moved = V[(V["up30"] == 1) | (V["dn30"] == 1)].copy()
moved["went_up"] = (moved["up30"] == 1).astype(int)
both = ((moved["up30"] == 1) & (moved["dn30"] == 1)).mean()
print(f"  {len(V):,} volatile candidates (p>=0.15); {len(moved):,} moved 30% "
      f"either way")
print(f"  of those, {both*100:.1f}% did BOTH within the 12h window")
one = moved[~((moved["up30"] == 1) & (moved["dn30"] == 1))]
print(f"  clean one-sided moves: {len(one):,} "
      f"({one['went_up'].mean()*100:.1f}% up)\n")
FE = ["vol_accel_15m", "vol_accel_1h", "vol_accel_4h", "qv_vs_med",
      "qvmax_ratio", "n_big_1h", "n_big_4h", "taker_buy_1h", "taker_buy_4h",
      "ret_1h", "ret_4h", "ret_24h", "rvol_1h", "rvol_burst", "range_comp",
      "pos_in_24h", "qv24_usd", "age_days", "hour"]
print(f"  {'feature':<18}{'went UP':>13}{'went DOWN':>13}{'t':>9}{'':>4}")
rows = []
for c in FE:
    if c not in one:
        continue
    x = one.loc[one.went_up == 1, c].dropna()
    y = one.loc[one.went_up == 0, c].dropna()
    if len(x) < 50 or len(y) < 50:
        continue
    se = np.sqrt(x.var(ddof=1)/len(x) + y.var(ddof=1)/len(y))
    t = (x.mean()-y.mean())/se if se > 0 else np.nan
    mark = " <--" if abs(t) >= 3 else ""
    print(f"  {c:<18}{x.median():>13,.3f}{y.median():>13,.3f}{t:>9.2f}{mark}")
    rows.append({"feature": c, "t": t})
R = pd.DataFrame(rows).sort_values("t", key=abs, ascending=False)
R.to_csv(OUT_DIR / "direction_features.csv", index=False)

print("\n  best directional separators:")
for _, r in R.head(4).iterrows():
    print(f"    {r['feature']:<20} t={r['t']:+.2f}")

print("\n" + "=" * 66)
print("3. HOW MUCH WOULD THE BEST SEPARATOR BUY?")
print("=" * 66)
top = R.iloc[0]["feature"]
one = one.dropna(subset=[top])
one["band"] = pd.qcut(one[top].rank(method="first"), 5, labels=False)
g = one.groupby("band")["went_up"].agg(["mean", "size"])
print(f"  P(up | moved) by quintile of {top}:")
for b, r in g.iterrows():
    print(f"    Q{int(b)+1}  n={int(r['size']):>5}  {r['mean']*100:5.1f}% up")
spread = g["mean"].max() - g["mean"].min()
print(f"\n  spread across quintiles: {spread*100:.1f}pp")
base_up = one["went_up"].mean()
print(f"  baseline P(up | moved) = {base_up*100:.1f}%")
need = 0.30/(0.30+0.15)
print(f"  to break even at TP+30%/SL-15% you need "
      f"P(up) > {100*0.15/0.45:.0f}%")
best_q = g["mean"].max()
print(f"  best quintile reaches {best_q*100:.1f}% "
      f"-> {'CLEARS the bar' if best_q > 0.15/0.45 else 'still short'}")
