#!/usr/bin/env python3
"""
Score for SIZE, not for reliability.

    python rank_big.py --budget 3

The live model is trained on "does this reach +5%", so its top band is where it
is most certain of a small win -- on the scored page the >=0.80 band's mean peak
(+17.8%) is actually LOWER than the 0.60-0.80 band's (+18.5%).  That is the
target doing its job, not a bug.  If what you want is the biggest move the day
can give, the target has to say so.

Six targets, same features (the 39 live/featurize.py can compute in the spike
minute), same walk-forward, same budget rule:

  p5 / p25 / p50   probability of clearing +5% / +25% / +50%
  log peak         regression on log1p(peak)      -- predicts the middle
  raw peak         regression on peak             -- chased by the tail
  q90 peak         quantile regression at the 90th percentile -- the upside

Judged on what the tail question actually asks: of the picks, how big, and how
many of the period's monsters did it catch.
"""

from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import argparse
import json

import numpy as np
import pandas as pd
from sklearn.ensemble import (HistGradientBoostingClassifier,
                              HistGradientBoostingRegressor)

from rank_causal import causal_picks
from rank_harness import FIRST_TEST, GB, load
from rank_live import LIVE
from vss.config import OUT_DIR

BIG = 1.00          # what counts as a monster
TARGETS = {
    "p5  (live model)": ("clf", 0.05),
    "p25": ("clf", 0.25),
    "p50": ("clf", 0.50),
    "log peak": ("log", None),
    "raw peak": ("raw", None),
    "q90 peak": ("q90", None),
}


def fit_predict(Xtr, ytr, Xte, kind, cut):
    if kind == "clf":
        m = HistGradientBoostingClassifier(**GB)
        m.fit(Xtr, (ytr >= cut).astype(int))
        return m.predict_proba(Xte)[:, 1]
    if kind == "log":
        m = HistGradientBoostingRegressor(**GB).fit(Xtr, np.log1p(ytr))
    elif kind == "raw":
        m = HistGradientBoostingRegressor(**GB).fit(Xtr, ytr)
    else:
        m = HistGradientBoostingRegressor(loss="quantile", quantile=0.9,
                                          **GB).fit(Xtr, ytr)
    return m.predict(Xte)


def walk(P, feats, kind, cut):
    s = pd.Series(np.nan, index=P.index, dtype=float)
    for m in sorted(x for x in P.month.unique() if x >= FIRST_TEST):
        tr, te = P.month < m, P.month == m
        if tr.sum() < 500:
            continue
        use = [f for f in feats if P.loc[tr, f].nunique(dropna=True) > 1]
        s[te] = fit_predict(P.loc[tr, use], P.loc[tr, "peak"],
                            P.loc[te, use], kind, cut)
    return s


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--budget", type=int, default=3)
    a = ap.parse_args()

    P = load("50x")
    feats = [f for f in LIVE if f in P.columns]
    T = P[P.month >= FIRST_TEST].copy()
    monsters = int((T.peak >= BIG).sum())
    print(f"\n  {len(T)} spikes, {T.date.nunique()} days, "
          f"{monsters} of them reached +{BIG*100:.0f}%   "
          f"({monsters/len(T):.1%} of all spikes)\n")

    out = {}
    for name, (kind, cut) in TARGETS.items():
        col = "s_" + name.split()[0]
        T[col] = walk(P, feats, kind, cut)[T.index]
        pk = causal_picks(T, col, a.budget)
        got = int((pk.peak >= BIG).sum())
        out[name] = {
            "picks": len(pk), "per_day": len(pk)/T[T.month >= "2026-01"].date.nunique(),
            "mean": float(pk.peak.mean()), "median": float(pk.peak.median()),
            "p25": float((pk.peak >= 0.25).mean()), "p50": float((pk.peak >= 0.50).mean()),
            "big": got, "big_share": got/monsters,
            # does the score ORDER size at the very top?
            "top_decile_corr": float(T.nlargest(len(T)//10, col)[col]
                                     .corr(T.nlargest(len(T)//10, col).peak,
                                           method="spearman")),
        }
        r = out[name]
        print(f"  {name:<17} {r['per_day']:4.2f}/day  mean {r['mean']:7.2%}  "
              f"med {r['median']:6.2%}  >=25% {r['p25']:5.1%}  >=50% {r['p50']:5.1%}  "
              f"caught {r['big']:2d}/{monsters} monsters ({r['big_share']:4.0%})")

    print("\n  does the score order SIZE at the top? "
          "(rank corr inside the top-scoring decile)")
    for name in TARGETS:
        print(f"    {name:<17} {out[name]['top_decile_corr']:+.3f}")

    (OUT_DIR / "rank_big.json").write_text(json.dumps(out, indent=1))
    print(f"\n  wrote {OUT_DIR / 'rank_big.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
