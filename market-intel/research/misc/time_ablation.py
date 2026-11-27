#!/usr/bin/env python3
"""
Is the model reading the calendar? Ablate every time-correlated feature.

    python time_ablation.py

Top-1 accuracy rises from 17.8% to 53.6% across quarters while accuracy at the
p>=0.30 gate stays flat between 25% and 44%. Improvement from accumulating
training data would be expected to lift both. That mismatch is the same shape as
the `ix` leak found earlier — a model keying on WHEN rather than WHAT — so it
gets tested rather than explained away.

`age_days` correlates +0.56 with calendar time, by far the strongest such
feature, and it is genuinely ambiguous: a coin's age is a real property (young
listings behave differently) AND a near-monotone function of the date. In
walk-forward, every test-set age exceeds every training age, so a tree can only
extrapolate — and if pump rates cluster in time, that extrapolation can look
like skill.

Three feature sets, same model and protocol:

    FULL        all 35 features
    NO AGE      age_days removed
    NO TIME     age_days, n_big_7d and n_big_14d removed — everything with
                |corr| > 0.14 against time

If the recent quarters hold up without them, the trend is real and comes from
training data. If it collapses, the headline was the calendar.
"""

from __future__ import annotations

import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
warnings.filterwarnings("ignore")

from sklearn.ensemble import RandomForestClassifier            # noqa: E402
from sklearn.impute import SimpleImputer                       # noqa: E402
from sklearn.pipeline import make_pipeline                     # noqa: E402

from vss.config import DATA_DIR, OUT_DIR                       # noqa: E402

RF_KW = dict(n_estimators=800, min_samples_leaf=5, max_features="sqrt")
EXCLUDE = {"ix", "symbol", "dday", "day", "entry_i", "entry_ts", "ts", "Y",
           "q", "_p", "dayi", "wk", "_day", "was_spike",
           "n_venues", "n_spot_venues"}

P = pd.read_parquet(DATA_DIR / "alldays_dataset.parquet")
ALL = [c for c in P.columns
       if c not in EXCLUDE and pd.api.types.is_numeric_dtype(P[c])]
SETS = {
    "FULL": ALL,
    "NO AGE": [c for c in ALL if c != "age_days"],
    "NO TIME": [c for c in ALL
                if c not in ("age_days", "n_big_7d", "n_big_14d")],
}
quarters = sorted(P["q"].unique())[2:]
print(f"{len(P):,} candidates | base {P['Y'].mean()*100:.2f}%")
print(f"quarters: {', '.join(quarters)}\n", flush=True)


def wilson(k, n, z=1.96):
    p = k/n; d = 1+z*z/n; c = (p+z*z/(2*n))/d
    h = z*np.sqrt(p*(1-p)/n + z*z/(4*n*n))/d
    return (100*max(c-h, 0), 100*min(c+h, 1))


res = {}
for name, F in SETS.items():
    parts = []
    for q in quarters:
        tr, te = P[P["q"] < q], P[P["q"] == q].copy()
        if len(tr) < 4000 or len(te) < 400:
            continue
        Xtr = np.nan_to_num(tr[F].to_numpy(float), nan=np.nan,
                            posinf=np.nan, neginf=np.nan)
        Xte = np.nan_to_num(te[F].to_numpy(float), nan=np.nan,
                            posinf=np.nan, neginf=np.nan)
        ytr = tr["Y"].to_numpy()
        ps = np.zeros(len(te))
        for s in range(3):
            m = make_pipeline(SimpleImputer(strategy="median"),
                              RandomForestClassifier(n_jobs=-1, random_state=s,
                                                     **RF_KW))
            m.fit(Xtr, ytr)
            ps += m.predict_proba(Xte)[:, 1]
        te["_p"] = ps / 3
        parts.append(te)
    S = pd.concat(parts).reset_index(drop=True)
    res[name] = S
    t = S.loc[S.groupby("dayi")["_p"].idxmax()]
    lo, hi = wilson(int(t["Y"].sum()), len(t))
    print(f"{name:<9} ({len(F):>2} feats)  top-1 {t['Y'].mean()*100:5.1f}% "
          f"[{lo:.1f}, {hi:.1f}]  lift {t['Y'].mean()/S['Y'].mean():.1f}x",
          flush=True)

print(f"\nPER QUARTER TOP-1")
print(f"{'quarter':<10}" + "".join(f"{n:>12}" for n in SETS))
for q in quarters:
    cells = []
    for n in SETS:
        S = res[n]
        g = S[S["q"] == q]
        if not len(g):
            cells.append(f"{'-':>12}")
            continue
        t = g.loc[g.groupby("dayi")["_p"].idxmax()]
        cells.append(f"{t['Y'].mean()*100:>11.1f}%")
    print(f"{q:<10}" + "".join(cells))

print(f"\nGATES")
print(f"{'gate':<7}" + "".join(f"{n:>22}" for n in SETS))
for thr in (0.25, 0.30, 0.40):
    cells = []
    for n in SETS:
        S = res[n]
        K = S[S["_p"] >= thr]
        cells.append(f"{len(K):>8} {K['Y'].mean()*100:>6.1f}%" if len(K) >= 8
                     else f"{'-':>15}")
    print(f"{thr:<7.2f}" + "".join(f"{c:>22}" for c in cells))

best = max(res, key=lambda n: res[n].loc[
    res[n].groupby("dayi")["_p"].idxmax()]["Y"].mean())
res[best].to_parquet(OUT_DIR / "ablation_best_scored.parquet", index=False)
print(f"\nbest set: {best}")
full_t = res["FULL"].loc[res["FULL"].groupby("dayi")["_p"].idxmax()]["Y"].mean()*100
nt_t = res["NO TIME"].loc[res["NO TIME"].groupby("dayi")["_p"].idxmax()]["Y"].mean()*100
print(f"removing every time-correlated feature costs "
      f"{full_t - nt_t:+.1f}pp of top-1")
if nt_t > full_t - 3:
    print("-> the result does NOT depend on calendar features")
else:
    print("-> a material part of the headline was the calendar")
