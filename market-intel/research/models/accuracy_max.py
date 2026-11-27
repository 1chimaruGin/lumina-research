#!/usr/bin/env python3
"""
Maximise ACCURACY of naming a coin that gains >50%. No leverage, no money.

    python accuracy_max.py

One metric decides everything here: pick the single best candidate each day,
and ask how often it goes on to gain 50% or more within a week. Everything else
— AUC, log-loss, portfolio value — is either a proxy or a distraction.

The model has never actually been tuned. Every result so far used one arbitrary
gradient-boosting configuration, trained on log-loss, evaluated by AUC. Three
things are wrong with that for this problem:

  IMBALANCE   positives are 4% of the pool. Untouched, the model spends its
              capacity being right about the 96% that do nothing.
  OBJECTIVE   log-loss and AUC score the whole ranking. We act on the top of it,
              and the two disagree — adding venue features raised AUC while
              LOWERING top-1.
  CALIBRATION gating on a probability only works if the probability means
              something. Isotonic calibration is fitted on past folds only.

Model families are swept alongside hyperparameters, because boosting is not
obviously the right inductive bias for a 4%-positive problem with heavy feature
correlation.

SELECTION HONESTY: configurations are ranked on the DEVELOPMENT quarters and the
winner is then scored once on a held-out final period it never influenced. The
development number is reported too, so the gap between them is visible — picking
the maximum of many configurations is optimistic by construction, and that
optimism is exactly what a holdout measures.
"""

from __future__ import annotations

import argparse
import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

warnings.filterwarnings("ignore")

from sklearn.calibration import CalibratedClassifierCV        # noqa: E402
from sklearn.ensemble import (ExtraTreesClassifier,           # noqa: E402
                              HistGradientBoostingClassifier,
                              RandomForestClassifier)
from sklearn.impute import SimpleImputer                      # noqa: E402
from sklearn.linear_model import LogisticRegression           # noqa: E402
from sklearn.pipeline import make_pipeline                    # noqa: E402
from sklearn.preprocessing import StandardScaler              # noqa: E402

from vss.config import DATA_DIR, OUT_DIR                      # noqa: E402

P = pd.read_parquet(OUT_DIR / "pipev2_C.parquet")
FEATS = [c for c in P.columns
         if c not in {"ix", "symbol", "dday", "entry_i", "entry_ts", "ts",
                      "Y", "q", "_p", "day"}
         and pd.api.types.is_numeric_dtype(P[c])]
print(f"{len(P):,} pooled candidates | {len(FEATS)} features | "
      f"base {P['Y'].mean()*100:.2f}%")
quarters = sorted(P["q"].unique())
print(f"quarters: {', '.join(quarters)}\n", flush=True)


def make(kind, **kw):
    if kind == "gbm":
        return HistGradientBoostingClassifier(
            early_stopping=True, validation_fraction=0.15, **kw)
    if kind == "rf":
        return make_pipeline(SimpleImputer(strategy="median"),
                             RandomForestClassifier(n_jobs=-1, **kw))
    if kind == "et":
        return make_pipeline(SimpleImputer(strategy="median"),
                             ExtraTreesClassifier(n_jobs=-1, **kw))
    if kind == "logit":
        return make_pipeline(SimpleImputer(strategy="median"),
                             StandardScaler(),
                             LogisticRegression(max_iter=3000, **kw))
    raise ValueError(kind)


def run_config(cfg, test_quarters, seeds=3, calibrate=False):
    """Walk-forward over the given test quarters; return the scored frame."""
    parts = []
    for q in test_quarters:
        tr, te = P[P["q"] < q], P[P["q"] == q].copy()
        if len(tr) < 4000 or len(te) < 400:
            continue
        Xtr, ytr = tr[FEATS].to_numpy(float), tr["Y"].to_numpy()
        Xte = te[FEATS].to_numpy(float)
        ps = np.zeros(len(te))
        n_ok = 0
        for s in range(seeds):
            kw = dict(cfg["kw"])
            if cfg["kind"] in ("gbm", "rf", "et"):
                kw["random_state"] = s
            m = make(cfg["kind"], **kw)
            if calibrate:
                m = CalibratedClassifierCV(m, method="isotonic", cv=3)
            try:
                m.fit(Xtr, ytr)
                ps += m.predict_proba(Xte)[:, 1]
                n_ok += 1
            except Exception:                                  # noqa: BLE001
                continue
        if n_ok == 0:
            continue
        te["_p"] = ps / n_ok
        parts.append(te)
    return pd.concat(parts).reset_index(drop=True) if parts else None


def top1(S):
    t = S.loc[S.groupby("dday")["_p"].idxmax()]
    return t["Y"].mean() * 100, len(t)


def prec_at(S, k_frac):
    k = max(int(len(S) * k_frac), 20)
    return S.nlargest(k, "_p")["Y"].mean() * 100


CONFIGS = [
    {"name": "gbm base",        "kind": "gbm",   "kw": dict(max_iter=300, learning_rate=.06, max_leaf_nodes=31, min_samples_leaf=60, l2_regularization=1.0)},
    {"name": "gbm deep",        "kind": "gbm",   "kw": dict(max_iter=500, learning_rate=.04, max_leaf_nodes=63, min_samples_leaf=40, l2_regularization=1.0)},
    {"name": "gbm shallow",     "kind": "gbm",   "kw": dict(max_iter=400, learning_rate=.05, max_leaf_nodes=15, min_samples_leaf=120, l2_regularization=2.0)},
    {"name": "gbm slow+reg",    "kind": "gbm",   "kw": dict(max_iter=800, learning_rate=.02, max_leaf_nodes=31, min_samples_leaf=100, l2_regularization=5.0)},
    {"name": "gbm balanced",    "kind": "gbm",   "kw": dict(max_iter=300, learning_rate=.06, max_leaf_nodes=31, min_samples_leaf=60, l2_regularization=1.0, class_weight="balanced")},
    {"name": "gbm bal+shallow", "kind": "gbm",   "kw": dict(max_iter=400, learning_rate=.05, max_leaf_nodes=15, min_samples_leaf=120, l2_regularization=2.0, class_weight="balanced")},
    {"name": "rf 600",          "kind": "rf",    "kw": dict(n_estimators=600, min_samples_leaf=15, max_features="sqrt")},
    {"name": "rf balanced",     "kind": "rf",    "kw": dict(n_estimators=600, min_samples_leaf=15, max_features="sqrt", class_weight="balanced_subsample")},
    {"name": "extratrees",      "kind": "et",    "kw": dict(n_estimators=800, min_samples_leaf=10, max_features="sqrt")},
    {"name": "logit L2",        "kind": "logit", "kw": dict(C=0.3, class_weight="balanced")},
]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--holdout", type=int, default=2,
                    help="final N quarters reserved for the winner only")
    ap.add_argument("--seeds", type=int, default=3)
    a = ap.parse_args()

    usable = quarters[2:]
    dev, hold = usable[:-a.holdout], usable[-a.holdout:]
    print(f"development quarters : {', '.join(dev)}")
    print(f"HELD OUT             : {', '.join(hold)}\n", flush=True)

    print(f"{'configuration':<18}{'top-1%':>9}{'days':>7}{'p@0.1%':>9}{'p@1%':>8}")
    rows = []
    for cfg in CONFIGS:
        S = run_config(cfg, dev, seeds=a.seeds)
        if S is None:
            print(f"{cfg['name']:<18}{'failed':>9}")
            continue
        t, nd = top1(S)
        rows.append({"name": cfg["name"], "top1": t, "days": nd,
                     "p001": prec_at(S, .001), "p01": prec_at(S, .01)})
        print(f"{cfg['name']:<18}{t:>8.1f}%{nd:>7}{rows[-1]['p001']:>8.1f}%"
              f"{rows[-1]['p01']:>7.1f}%", flush=True)

    R = pd.DataFrame(rows).sort_values("top1", ascending=False)
    R.to_csv(OUT_DIR / "accuracy_max_dev.csv", index=False)
    best_name = R.iloc[0]["name"]
    best = next(c for c in CONFIGS if c["name"] == best_name)
    print(f"\nbest on development: {best_name} ({R.iloc[0]['top1']:.1f}%)")

    print(f"\nCALIBRATION on the winner (development quarters)")
    Sc = run_config(best, dev, seeds=a.seeds, calibrate=True)
    if Sc is not None:
        tc, _ = top1(Sc)
        print(f"  uncalibrated {R.iloc[0]['top1']:5.1f}%   "
              f"isotonic {tc:5.1f}%")

    print(f"\n--- HELD-OUT TEST: {', '.join(hold)} ---")
    Sh = run_config(best, hold, seeds=a.seeds)
    base_h = P[P["q"].isin(hold)]["Y"].mean() * 100
    if Sh is not None:
        th, ndh = top1(Sh)
        print(f"  {best_name}: top-1 {th:.1f}% over {ndh} days "
              f"(base {base_h:.2f}%, lift {th/max(base_h,1e-9):.1f}x)")
        print(f"  development said {R.iloc[0]['top1']:.1f}% -> "
              f"selection optimism {R.iloc[0]['top1']-th:+.1f}pp")
        print(f"\n  confidence gates on held-out data")
        print(f"  {'p >=':<8}{'names':>7}{'days':>6}{'acc%':>8}")
        for thr in (0.20, 0.30, 0.40, 0.50, 0.60):
            K = Sh[Sh["_p"] >= thr]
            if len(K) < 8:
                continue
            print(f"  {thr:<8.2f}{len(K):>7}{K['dday'].nunique():>6}"
                  f"{K['Y'].mean()*100:>7.1f}%")
        Sh.to_parquet(OUT_DIR / "accuracy_max_holdout.parquet", index=False)
    print(f"\n-> {OUT_DIR / 'accuracy_max_dev.csv'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
