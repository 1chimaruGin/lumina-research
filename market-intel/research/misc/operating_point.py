#!/usr/bin/env python3
"""
Precision AND recall: the whole curve, so the operating point is chosen once.

    python operating_point.py

Everything so far has been reported at the top 1%, which is the precision end
of the curve and says nothing about how many super pumps were missed. Both
numbers matter and they trade against each other, so here is the trade laid out
rather than a single flattering point.

  precision  of the spikes we call, the share that reach the target
  recall     of ALL spikes that reached the target, the share we called
  lift       precision divided by the base rate

Thresholds are causal throughout -- taken from months before the one being
judged, exactly as the live app does. The point of this script is to pick a
row, freeze it, and not revisit it while the forward test runs.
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
from rank_harness import FIRST_TEST, GB, load
from rank_live import LIVE
from vss.config import OUT_DIR

warnings.filterwarnings("ignore")
TARGETS = (0.20, 0.30, 0.50)
QS = (0.999, 0.995, 0.99, 0.98, 0.95, 0.90, 0.85, 0.80, 0.70, 0.50)


def walk(P, feats):
    s = pd.Series(np.nan, index=P.index, dtype=float)
    for m in sorted(x for x in P.month.unique() if x >= FIRST_TEST):
        tr, te = P.month < m, P.month == m
        if tr.sum() < 500:
            continue
        use = [f for f in feats if P.loc[tr, f].nunique(dropna=True) > 1]
        s[te] = HistGradientBoostingRegressor(
            loss="quantile", quantile=0.90, **GB).fit(
            P.loc[tr, use], np.log1p(P.loc[tr, "peak"])).predict(P.loc[te, use])
    return s


def called(T, col, q):
    """Rows the rule would have taken, threshold from prior months only."""
    keep = []
    for m in sorted(T.month.unique()):
        pri = T[T.month < m]
        if len(pri) < 800:
            continue
        Mo = T[T.month == m]
        keep.append(Mo[Mo[col] >= pri[col].quantile(q)])
    return pd.concat(keep) if keep else T.iloc[:0]


def main() -> int:
    P = load("50x")
    feats = [f for f in LIVE if f in P.columns]
    T = P[P.month >= FIRST_TEST].copy()
    T["v3"] = walk(P, feats)[T.index]
    T = T.dropna(subset=["v3"])
    # only months that can actually be judged (need prior history for a threshold)
    judged = [m for m in sorted(T.month.unique()) if len(T[T.month < m]) >= 800]
    J = T[T.month.isin(judged)]
    days = J.date.nunique()
    print(f"\n  judged window {J.month.min()}..{J.month.max()}   "
          f"{len(J)} spikes over {days} days")
    for b in TARGETS:
        print(f"  spikes reaching +{int(b*100)}%: {(J.peak >= b).sum()} "
              f"({(J.peak >= b).mean():.2%} base)")

    out = {}
    for b in TARGETS:
        tot = int((J.peak >= b).sum())
        print(f"\n  TARGET +{int(b*100)}%   ({tot} such spikes in the window)")
        print(f"  {'cut':<8}{'calls/day':>10}{'n':>6}{'precision':>11}{'wilson':>14}"
              f"{'recall':>9}{'lift':>7}{'F1':>7}")
        rows = []
        for q in QS:
            K = called(J, "v3", q)
            if len(K) < 5:
                continue
            k = int((K.peak >= b).sum())
            prec = k/len(K)
            rec = k/max(tot, 1)
            f1 = 2*prec*rec/(prec + rec) if (prec + rec) else 0.0
            lo, hi = wilson(k, len(K))
            ci = f"[{lo:.0%},{hi:.0%}]"
            rows.append({"q": q, "per_day": len(K)/days, "n": int(len(K)),
                         "precision": prec, "lo": lo, "hi": hi,
                         "recall": rec, "lift": prec/(J.peak >= b).mean(), "f1": f1})
            print(f"  {q:<8.3f}{len(K)/days:>10.2f}{len(K):>6}{prec:>11.1%}{ci:>14}"
                  f"{rec:>9.1%}{prec/(J.peak >= b).mean():>6.1f}x{f1:>7.3f}")
        out[f"p{int(b*100)}"] = rows
        best = max(rows, key=lambda r: r["f1"])
        print(f"    best F1 at cut {best['q']}: precision {best['precision']:.1%}, "
              f"recall {best['recall']:.1%}, {best['per_day']:.2f} calls/day")

    (OUT_DIR / "operating_point.json").write_text(json.dumps(out, indent=1, default=float))
    print(f"\n  wrote {OUT_DIR / 'operating_point.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
