#!/usr/bin/env python3
"""
Is the 7-day embargo's cost a leak, or just less recent data?

    python rank_recency.py

rank_leak.py found that embargoing an extra 7 days before each test month costs
-0.66% of the top-3 peak.  Two readings: (a) those rows were leaking, or (b)
they were the most recent rows and recency is worth something.  A 24h embargo,
which removes exactly the outcome-window overlap, costs nothing -- which already
points at (b), but the control settles it: drop the SAME NUMBER of rows from the
oldest end of the training window instead.  If old rows are as valuable as
recent ones, the two cuts cost the same and the 7d result means leakage; if only
the recent cut hurts, it is recency.
"""

from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor

from rank_harness import CAUSAL, EXTRA, FIRST_TEST, GB, day_metrics, load, paired

DAY_MS = 86_400_000


def run(P: pd.DataFrame, feats: list[str], mode: str) -> pd.Series:
    score = pd.Series(np.nan, index=P.index, dtype=float)
    for m in sorted(x for x in P.month.unique() if x >= FIRST_TEST):
        start = pd.Timestamp(m + "-01", tz="UTC").value // 10**6
        base = P.month < m
        cut = base & (P.ts + DAY_MS + 7 * DAY_MS <= start)      # the 7d embargo
        if mode == "recent":                                     # drop newest
            tr = cut
        elif mode == "oldest":                                   # drop as many, oldest first
            n_drop = int(base.sum() - cut.sum())
            idx = P.index[base].to_numpy()
            tr = base.copy()
            tr[idx[:n_drop]] = False          # P is ts-sorted, so these are the oldest
        else:
            tr = base
        te = P.month == m
        if tr.sum() < 500:
            continue
        use = [f for f in feats if P.loc[tr, f].nunique(dropna=True) > 1]
        mdl = HistGradientBoostingRegressor(**GB)
        mdl.fit(P.loc[tr, use], np.log1p(P.loc[tr, "peak"]))
        score[te] = mdl.predict(P.loc[te, use])
    return score


def main() -> int:
    P = load("50x")
    assert P.ts.is_monotonic_increasing, "oldest-first drop assumes ts order"
    feats = [f for f in CAUSAL if f in P.columns]
    feats += [f for f in EXTRA if f in P.columns and f not in feats]
    T = P[P.month >= FIRST_TEST].copy()

    for mode, label in (("full", "all training rows"),
                        ("recent", "drop newest 7d (the embargo)"),
                        ("oldest", "drop oldest, same count")):
        T[mode] = run(P, feats, mode)[T.index]
        m = day_metrics(T, mode)
        print(f"  {label:<30} top1 peak {m[1]['mean_peak']:7.2%}   "
              f"top3 capture {m[3]['capture']:6.1%} peak {m[3]['mean_peak']:7.2%}",
              flush=True)

    print("\n  paired against all training rows (top-3 peak)")
    for mode in ("recent", "oldest"):
        v = paired(T, mode, "full", 3)
        print(f"    {mode:<8} {v['diff']:+7.2%}  "
              f"95% CI [{v['lo']:+.2%}, {v['hi']:+.2%}]")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
