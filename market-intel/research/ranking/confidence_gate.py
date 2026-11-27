#!/usr/bin/env python3
"""
Top-1 accuracy as a function of how confident the model has to be.

    python confidence_gate.py

Earlier confidence gates failed: thresholding the rule score, or the day-only
GBM score, did not raise accuracy at all. The pooled model is the first one
whose top confidence bucket separates cleanly, so it is worth testing properly
rather than reading off an in-sample quintile table.

Two selection modes, because they answer different questions:

    TOP-1 GATED   still one name per day, but stay silent unless that name
                  clears the bar. This is the "3 names or an explicit no pick
                  today" design.
    ANY ABOVE     name every candidate above the bar, which may be none on a
                  quiet day and several on a good one. Fewer decision days, more
                  names per day.

Every threshold is a percentile of the scores seen in STRICTLY EARLIER quarters.
A cut chosen on the quarter being measured is not a cut, and at these small
surviving sample sizes that mistake is worth several points.

Wilson intervals throughout: the whole point of a tight gate is that it fires
rarely, and a rare-firing rule is exactly where a headline number lies.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from vss.config import OUT_DIR                                # noqa: E402


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (np.nan, np.nan)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * np.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (100 * max(c - h, 0), 100 * min(c + h, 1))


S = pd.read_parquet(OUT_DIR / "top1_scored_pool.parquet")
S["dday"] = pd.to_datetime(S["dday"])
qs = sorted(S["q"].unique())
ndays_all = S["dday"].nunique()
print(f"{len(S):,} scored candidates | {ndays_all} days | "
      f"pool base {S['Y'].mean()*100:.2f}%\n")

# ── calibration: does a higher score mean a higher chance? ───────────────
print("CALIBRATION over ALL candidates (is the probability meaningful?)")
S["_b"] = pd.qcut(S["_p"], 10, labels=False, duplicates="drop")
for b, g in S.groupby("_b"):
    lo, hi = wilson(int(g["Y"].sum()), len(g))
    print(f"  decile {int(b)+1:>2}  n={len(g):>6}  mean p={g['_p'].mean():.3f}"
          f"   actual {g['Y'].mean()*100:5.2f}%  [{lo:.2f}, {hi:.2f}]")

top = S.loc[S.groupby("dday")["_p"].idxmax()].reset_index(drop=True)

print(f"\nTOP-1 GATED — one name a day, silent below the bar")
print(f"{'gate (past pct)':<18}{'picks':>7}{'cover%':>8}{'acc%':>8}"
      f"{'95% CI':>16}{'dump%':>8}")
rows = []
for pc in (0, 50, 70, 80, 90, 95):
    keep = []
    for i, q in enumerate(qs):
        past = S[S["q"] < q]["_p"]
        cur = top[top["q"] == q]
        if len(past) < 500 or cur.empty:
            continue
        keep.append(cur[cur["_p"] >= np.percentile(past, pc)])
    if not keep:
        continue
    K = pd.concat(keep)
    if len(K) < 10:
        continue
    tot = len(pd.concat([top[top["q"] == q] for q in qs[1:]]))
    lo, hi = wilson(int(K["Y"].sum()), len(K))
    print(f"p{pc:<17}{len(K):>7}{100*len(K)/max(tot,1):>7.1f}%"
          f"{K['Y'].mean()*100:>7.1f}%{f'[{lo:.1f}, {hi:.1f}]':>16}"
          f"{K['Ydump'].mean()*100:>7.1f}%")
    rows.append({"mode": "top1", "gate": pc, "n": len(K),
                 "acc": K["Y"].mean() * 100, "lo": lo, "hi": hi})

print(f"\nANY ABOVE THE BAR — every candidate that clears it")
print(f"{'gate (past pct)':<18}{'names':>7}{'days':>7}{'names/day':>11}"
      f"{'acc%':>8}{'95% CI':>16}")
for pc in (90, 95, 98, 99, 99.5, 99.9):
    keep = []
    for i, q in enumerate(qs):
        past = S[S["q"] < q]["_p"]
        cur = S[S["q"] == q]
        if len(past) < 500 or cur.empty:
            continue
        keep.append(cur[cur["_p"] >= np.percentile(past, pc)])
    if not keep:
        continue
    K = pd.concat(keep)
    if len(K) < 10:
        continue
    lo, hi = wilson(int(K["Y"].sum()), len(K))
    nd = K["dday"].nunique()
    print(f"p{pc:<17}{len(K):>7}{nd:>7}{len(K)/max(nd,1):>11.2f}"
          f"{K['Y'].mean()*100:>7.1f}%{f'[{lo:.1f}, {hi:.1f}]':>16}")
    rows.append({"mode": "any", "gate": pc, "n": len(K),
                 "acc": K["Y"].mean() * 100, "lo": lo, "hi": hi})

R = pd.DataFrame(rows)
R.to_csv(OUT_DIR / "confidence_gate.csv", index=False)
b = R.sort_values("acc", ascending=False).iloc[0]
print(f"\nhighest accuracy: {b['acc']:.1f}% [{b['lo']:.1f}, {b['hi']:.1f}] "
      f"({b['mode']}, gate p{b['gate']}, n={int(b['n'])})")
print(f"pool base rate {S['Y'].mean()*100:.2f}%  ->  "
      f"lift {b['acc']/max(S['Y'].mean()*100,1e-9):.2f}x")
print(f"-> {OUT_DIR / 'confidence_gate.csv'}")
