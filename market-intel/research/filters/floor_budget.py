#!/usr/bin/env python3
"""
Compare candidate pools AT THE SAME NUMBER OF TRADES PER DAY.

    python floor_budget.py

floor_grid.py showed each pool's top 1% and top 5%, but those are different
trade counts -- $300K+rng_p70 looks best at 68.2% while firing one signal every
17 days, which is not the same product as something firing daily. A pool is
only better if it wins at a budget you would actually run.

So: rank each pool's spikes by the same walk-forward score, take the best N per
day, and compare hit rates at matched N. Capital is the binding constraint, not
signals, so this is the comparison that decides the floor.
"""

from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import json
import warnings

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor

from improve_models import wilson
from rank_harness import FIRST_TEST, GB
from rank_live import LIVE
from vss.config import OUT_DIR

warnings.filterwarnings("ignore")
BIG = 0.20
BUDGETS = (0.5, 1, 2, 4)


def main() -> int:
    F = pd.read_csv(OUT_DIR / "feat50lo.csv")
    F["am"] = F.s_cl.abs()
    F["peak"] = F.max_gain.clip(lower=0.0)
    F["month"] = pd.to_datetime(F.ts, unit="ms").dt.strftime("%Y-%m")
    F["d"] = pd.to_datetime(F.ts, unit="ms").dt.date
    feats = [f for f in LIVE if f in F.columns]
    p50, p70 = F.s_rng.quantile(0.50), F.s_rng.quantile(0.70)

    pools = {
        "$200K": F.qv >= 200_000,
        "$300K  (current)": F.qv >= 300_000,
        "$500K": F.qv >= 500_000,
        "$200K +rng p50": (F.qv >= 200_000) & (F.s_rng >= p50),
        "$300K +rng p50": (F.qv >= 300_000) & (F.s_rng >= p50),
        "$300K +rng p70": (F.qv >= 300_000) & (F.s_rng >= p70),
    }
    print(f"\nsuperset {len(F)} spikes, {F.d.nunique()} days\n")
    print("  hit rate on +20%, taking the top N scored spikes PER DAY")
    print(f"  {'pool':<20}{'cand/day':>9}" +
          "".join(f"{f'N={b}':>18}" for b in BUDGETS))

    res = {}
    for name, mask in pools.items():
        P = F[mask].copy()
        s = pd.Series(np.nan, index=P.index, dtype=float)
        for m in sorted(x for x in P.month.unique() if x >= FIRST_TEST):
            tr, te = P.month < m, P.month == m
            if tr.sum() < 400 or not te.any():
                continue
            use = [f for f in feats if P.loc[tr, f].nunique(dropna=True) > 1]
            s[te] = HistGradientBoostingRegressor(
                loss="quantile", quantile=0.90, **GB).fit(
                P.loc[tr, use], np.log1p(P.loc[tr, "peak"])).predict(P.loc[te, use])
        D = P.dropna(subset=["s" if "s" in P else "peak"]).copy()
        D["s"] = s[s.notna()]
        D = D.dropna(subset=["s"])
        days = D.d.nunique()
        cells, r = [], {"cand_per_day": len(D)/days}
        for b in BUDGETS:
            # top b per day; b<1 means one pick every 1/b days, taken as the
            # best scoring day-picks overall so the budget is honoured on average
            take = D.sort_values("s", ascending=False).groupby("d").head(max(int(b), 1))
            if b < 1:
                take = take.nlargest(int(round(days*b)), "s")
            k = int((take.peak >= BIG).sum())
            lo, hi = wilson(k, len(take)) if len(take) else (0, 0)
            cells.append(f"{k/max(len(take),1):>7.1%} [{lo:.0%},{hi:.0%}]")
            r[f"n{b}"] = len(take); r[f"p{b}"] = k/max(len(take), 1)
        print(f"  {name:<20}{len(D)/days:>9.1f}" + "".join(f"{c:>18}" for c in cells))
        res[name] = r
    (OUT_DIR / "floor_budget.json").write_text(json.dumps(res, indent=1, default=float))
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
