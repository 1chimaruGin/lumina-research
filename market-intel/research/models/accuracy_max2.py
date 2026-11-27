#!/usr/bin/env python3
"""
Push top-1 accuracy further: tune the winner, then blend model families.

    python accuracy_max2.py

The first sweep found that a random forest names a better coin than gradient
boosting (23.0% vs 19.7% on development, 23.3% on held-out data), and that
isotonic calibration HURT — it smooths exactly the extreme tail we select from.

Two things left on the table:

  TUNING   the forest was a single arbitrary configuration. Leaf size and
           feature subsampling both control how far a tree will chase a 4%
           positive class, and neither has been searched.
  BLENDING logistic regression scored 21.9% — close to the forest, from a
           completely different inductive bias, with a BETTER top-1% precision
           (18.7% vs 15.9%). Two strong models that disagree are worth more
           blended than either alone; two that agree add nothing. Rank-averaging
           is used rather than probability-averaging, since the families are not
           on a common probability scale and one of them is not calibrated.

Same protocol as before: rank on development quarters, score the winner once on
a held-out period it never touched, and report both so the selection optimism is
visible rather than assumed away.
"""

from __future__ import annotations

import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
warnings.filterwarnings("ignore")

from sklearn.ensemble import (HistGradientBoostingClassifier,  # noqa: E402
                              RandomForestClassifier)
from sklearn.impute import SimpleImputer                       # noqa: E402
from sklearn.linear_model import LogisticRegression            # noqa: E402
from sklearn.pipeline import make_pipeline                     # noqa: E402
from sklearn.preprocessing import StandardScaler               # noqa: E402

from vss.config import OUT_DIR                                 # noqa: E402

P = pd.read_parquet(OUT_DIR / "pipev2_C.parquet")
FEATS = [c for c in P.columns
         if c not in {"ix", "symbol", "dday", "entry_i", "entry_ts", "ts",
                      "Y", "q", "_p", "day"}
         and pd.api.types.is_numeric_dtype(P[c])]
quarters = sorted(P["q"].unique())
usable = quarters[2:]
DEV, HOLD = usable[:-2], usable[-2:]
print(f"{len(P):,} candidates | {len(FEATS)} features | base {P['Y'].mean()*100:.2f}%")
print(f"dev {', '.join(DEV)} | held out {', '.join(HOLD)}\n", flush=True)


def rf(**kw):
    return make_pipeline(SimpleImputer(strategy="median"),
                         RandomForestClassifier(n_jobs=-1, **kw))


def logit(**kw):
    return make_pipeline(SimpleImputer(strategy="median"), StandardScaler(),
                         LogisticRegression(max_iter=3000, **kw))


def gbm(**kw):
    return HistGradientBoostingClassifier(early_stopping=True,
                                          validation_fraction=.15, **kw)


def score(builder, qs, seeds=3):
    """Walk-forward scores; returns the frame with a _p column."""
    parts = []
    for q in qs:
        tr, te = P[P["q"] < q], P[P["q"] == q].copy()
        if len(tr) < 4000 or len(te) < 400:
            continue
        Xtr, ytr = tr[FEATS].to_numpy(float), tr["Y"].to_numpy()
        Xte = te[FEATS].to_numpy(float)
        ps = np.zeros(len(te))
        for s in range(seeds):
            m = builder(s)
            m.fit(Xtr, ytr)
            ps += m.predict_proba(Xte)[:, 1]
        te["_p"] = ps / seeds
        parts.append(te)
    return pd.concat(parts).reset_index(drop=True) if parts else None


def top1(S):
    return S.loc[S.groupby("dday")["_p"].idxmax()]["Y"].mean() * 100


def pk(S, f):
    return S.nlargest(max(int(len(S) * f), 20), "_p")["Y"].mean() * 100


print("RANDOM FOREST TUNING (development)")
print(f"{'config':<30}{'top-1%':>9}{'p@0.1%':>9}{'p@1%':>8}")
grid = []
for leaf in (5, 15, 40):
    for mf in ("sqrt", 0.3):
        grid.append({"n_estimators": 800, "min_samples_leaf": leaf,
                     "max_features": mf})
grid.append({"n_estimators": 1500, "min_samples_leaf": 15, "max_features": "sqrt"})
grid.append({"n_estimators": 800, "min_samples_leaf": 15, "max_features": "sqrt",
             "class_weight": "balanced_subsample"})
best, rows, cache = None, [], {}
for kw in grid:
    S = score(lambda s, kw=kw: rf(random_state=s, **kw), DEV)
    if S is None:
        continue
    t = top1(S)
    lab = f"leaf={kw['min_samples_leaf']} mf={kw['max_features']} n={kw['n_estimators']}"
    if kw.get("class_weight"):
        lab += " bal"
    rows.append({"cfg": lab, "kw": kw, "top1": t})
    cache[lab] = S
    print(f"{lab:<30}{t:>8.1f}%{pk(S,.001):>8.1f}%{pk(S,.01):>7.1f}%", flush=True)
    if best is None or t > best["top1"]:
        best = rows[-1]
print(f"\nbest forest: {best['cfg']} ({best['top1']:.1f}%)")

print("\nBLENDS (rank-average of standardised ranks, development)")
S_rf = cache[best["cfg"]]
S_lg = score(lambda s: logit(C=0.3, class_weight="balanced"), DEV, seeds=1)
S_gb = score(lambda s: gbm(max_iter=400, learning_rate=.05, max_leaf_nodes=15,
                           min_samples_leaf=120, l2_regularization=2.0,
                           class_weight="balanced", random_state=s), DEV)


def blend(frames, weights=None):
    base = frames[0][["symbol", "dday", "entry_ts", "Y", "q"]].copy()
    w = weights or [1.0] * len(frames)
    r = np.zeros(len(base))
    for f, wi in zip(frames, w):
        r += wi * f.groupby("dday")["_p"].rank(pct=True).to_numpy()
    base["_p"] = r / sum(w)
    return base


combos = {
    "RF alone": [S_rf],
    "RF + logit": [S_rf, S_lg],
    "RF + GBM": [S_rf, S_gb],
    "RF + logit + GBM": [S_rf, S_lg, S_gb],
    "RF*2 + logit": [S_rf, S_rf, S_lg],
}
print(f"{'blend':<22}{'top-1%':>9}{'p@0.1%':>9}{'p@1%':>8}")
bb = None
for name, fr in combos.items():
    if any(f is None for f in fr):
        continue
    B = blend(fr)
    t = top1(B)
    print(f"{name:<22}{t:>8.1f}%{pk(B,.001):>8.1f}%{pk(B,.01):>7.1f}%")
    if bb is None or t > bb[1]:
        bb = (name, t, fr)

print(f"\nbest overall on development: {bb[0]} ({bb[1]:.1f}%)")

print(f"\n--- HELD OUT: {', '.join(HOLD)} ---")
H_rf = score(lambda s: rf(random_state=s, **best["kw"]), HOLD)
H_lg = score(lambda s: logit(C=0.3, class_weight="balanced"), HOLD, seeds=1)
H_gb = score(lambda s: gbm(max_iter=400, learning_rate=.05, max_leaf_nodes=15,
                           min_samples_leaf=120, l2_regularization=2.0,
                           class_weight="balanced", random_state=s), HOLD)
hmap = {"RF alone": [H_rf], "RF + logit": [H_rf, H_lg], "RF + GBM": [H_rf, H_gb],
        "RF + logit + GBM": [H_rf, H_lg, H_gb], "RF*2 + logit": [H_rf, H_rf, H_lg]}
base_h = P[P["q"].isin(HOLD)]["Y"].mean() * 100
HB = blend(hmap[bb[0]])
th = top1(HB)
print(f"  {bb[0]}: top-1 {th:.1f}% over {HB['dday'].nunique()} days "
      f"(base {base_h:.2f}%, lift {th/max(base_h,1e-9):.1f}x)")
print(f"  development said {bb[1]:.1f}% -> optimism {bb[1]-th:+.1f}pp")
print(f"\n  all blends on held-out data (for reference, not selection)")
for name, fr in hmap.items():
    if any(f is None for f in fr):
        continue
    B = blend(fr)
    print(f"    {name:<20}{top1(B):>7.1f}%")
HB.to_parquet(OUT_DIR / "accuracy_max2_holdout.parquet", index=False)
H_rf.to_parquet(OUT_DIR / "accuracy_max2_rf_holdout.parquet", index=False)
print(f"\n-> {OUT_DIR / 'accuracy_max2_holdout.parquet'}")
