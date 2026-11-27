#!/usr/bin/env python3
"""
Retarget the score: higher score should mean a higher chance of a SUPER pump.

    python superpump_study.py

The shipped score regresses log1p(peak). That target is dominated by the
ordinary cases -- most spikes land between +2% and +8%, so the fit spends its
capacity there and a +60% runner is just a large residual. Asking directly for
P(peak >= 20%) changes what the model is allowed to care about.

Judged the way the goal is stated, not the way a classifier is usually judged:

  gradient   P(peak >= 20/30/50%) by score decile -- must climb, and must keep
             climbing in the top decile
  capture    what share of ALL super pumps land in the top 10% of the score.
             This is the number that matters: if a +60% runner scores 0.86 while
             a dud scores 0.94, capture is what says so
  lift       P(super | top 1%) against the base rate

Same 39 live features, monthly walk-forward, thresholds never from the month
being judged.
"""

from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import argparse
import json
import warnings

import numpy as np
import pandas as pd
from sklearn.ensemble import (HistGradientBoostingClassifier,
                              HistGradientBoostingRegressor)
from scipy.stats import spearmanr

from improve_models import wilson
from rank_harness import FIRST_TEST, GB, load
from rank_live import LIVE
from vss.config import OUT_DIR

warnings.filterwarnings("ignore")
BIGS = (0.20, 0.30, 0.50)


def walk(P, feats, kind, cut=None, cap=None):
    s = pd.Series(np.nan, index=P.index, dtype=float)
    for m in sorted(x for x in P.month.unique() if x >= FIRST_TEST):
        tr, te = P.month < m, P.month == m
        if tr.sum() < 500:
            continue
        use = [f for f in feats if P.loc[tr, f].nunique(dropna=True) > 1]
        X, Xte = P.loc[tr, use], P.loc[te, use]
        if kind == "clf":
            y = (P.loc[tr, "peak"] >= cut).astype(int)
            if y.nunique() < 2:
                continue
            s[te] = HistGradientBoostingClassifier(**GB).fit(X, y).predict_proba(Xte)[:, 1]
        elif kind == "reg":
            y = P.loc[tr, "peak"]
            if cap is not None:
                y = y.clip(upper=cap)
            s[te] = HistGradientBoostingRegressor(**GB).fit(X, np.log1p(y)).predict(Xte)
        elif kind == "rank":
            # rank within the day: asks "was this the day's biggest", which is
            # scale-free and so is not dominated by the ordinary cases
            y = P.loc[tr].groupby("date").peak.rank(pct=True)
            s[te] = HistGradientBoostingRegressor(**GB).fit(X, y).predict(Xte)
    return s


def judge(T, col, name, out):
    D = T.dropna(subset=[col]).copy()
    D["dec"] = pd.qcut(D[col].rank(method="first"), 10, labels=False) + 1
    line = {}
    print(f"\n  {name}")
    for b in BIGS:
        by = D.groupby("dec").apply(lambda g: (g.peak >= b).mean(), include_groups=False)
        top = D[D.dec == 10]
        capture = (top.peak >= b).sum()/max((D.peak >= b).sum(), 1)
        k = int((top.peak >= b).sum())
        lo, hi = wilson(k, len(top))
        line[f"p{int(b*100)}"] = {"deciles": [float(v) for v in by],
                                  "top_rate": k/len(top), "lo": lo, "hi": hi,
                                  "capture": float(capture),
                                  "base": float((D.peak >= b).mean())}
        print(f"    >={int(b*100)}%  deciles " +
              " ".join(f"{v:4.1%}" for v in by) +
              f"   top10% {k/len(top):5.1%} [{lo:.0%},{hi:.0%}]"
              f"  captures {capture:5.1%} of all  (base {(D.peak >= b).mean():.1%})")
    q99 = D[D[col] >= D[col].quantile(0.99)]
    r20 = (q99.peak >= 0.20).mean()
    line["top1_p20"] = float(r20)
    line["rho"] = float(spearmanr(D[col], D.peak).statistic)
    print(f"    top 1% (n={len(q99)}): >=20% {r20:.1%}, "
          f">=50% {(q99.peak >= .50).mean():.1%}, median peak {q99.peak.median():.2%}"
          f"   |  spearman {line['rho']:+.3f}")
    out[name] = line


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.parse_args()
    P = load("50x")
    feats = [f for f in LIVE if f in P.columns]
    T = P[P.month >= FIRST_TEST].copy()
    print(f"\n  {len(T)} spikes, {T.date.nunique()} days")
    print(f"  base rates: " + "  ".join(
        f">={int(b*100)}% {(T.peak >= b).mean():.2%}" for b in BIGS))

    out = {}
    T["v2"] = walk(P, feats, "reg", cap=1.0)[T.index]
    judge(T, "v2", "v2 shipped (log peak, cap +100%)", out)
    T["logfull"] = walk(P, feats, "reg")[T.index]
    judge(T, "logfull", "log peak, no cap", out)
    for b in BIGS:
        c = f"p{int(b*100)}"
        T[c] = walk(P, feats, "clf", cut=b)[T.index]
        judge(T, c, f"P(peak >= {int(b*100)}%) direct", out)
    T["dayrank"] = walk(P, feats, "rank")[T.index]
    judge(T, "dayrank", "within-day rank target", out)
    # a blend of the three super-pump probabilities, by rank
    T["blend"] = np.mean([T[f"p{int(b*100)}"].rank(pct=True) for b in BIGS], axis=0)
    judge(T, "blend", "blend of p20/p30/p50", out)

    (OUT_DIR / "superpump_study.json").write_text(json.dumps(out, indent=1, default=float))
    T[["symbol", "ts", "date", "month", "peak", "max_gain", "v2", "logfull",
       "p20", "p30", "p50", "dayrank", "blend"]].to_parquet(
        OUT_DIR / "superpump_scores.parquet", index=False)
    print(f"\n  wrote {OUT_DIR / 'superpump_study.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
