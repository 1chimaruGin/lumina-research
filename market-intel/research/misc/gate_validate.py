#!/usr/bin/env python3
"""
Do the confidence gates hold outside the two quarters they were read off?

    python gate_validate.py

The tuned forest reports 50.5% at p>=0.30 and 95.2% at p>=0.50 on held-out data.
The second of those spans three calendar days. A gate that fires on three days
is not measuring a property of the model, it is measuring three days.

Two checks decide it:

  SECOND SAMPLE   the same absolute thresholds applied to the DEVELOPMENT
                  quarters. The gates were never used to choose anything, so
                  development is a fair independent sample for them even though
                  it selected the model.
  CLUSTERING      names collapsed to coin-weeks. One coin appearing on four
                  consecutive decision days is one bet; counting it four times
                  inflates both the sample size and the apparent accuracy.

A threshold worth trusting has to survive both, and has to fire on enough
distinct days that it is describing a rule rather than an episode.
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

from vss.config import OUT_DIR                                 # noqa: E402

RF_KW = dict(n_estimators=800, min_samples_leaf=5, max_features="sqrt")
P = pd.read_parquet(OUT_DIR / "pipev2_C.parquet")
FEATS = [c for c in P.columns
         if c not in {"ix", "symbol", "dday", "entry_i", "entry_ts", "ts",
                      "Y", "q", "_p", "day"}
         and pd.api.types.is_numeric_dtype(P[c])]
quarters = sorted(P["q"].unique())
usable = quarters[2:]
DEV, HOLD = usable[:-2], usable[-2:]


def wilson(k, n, z=1.96):
    if n == 0:
        return (np.nan, np.nan)
    p = k / n; d = 1 + z*z/n; c = (p + z*z/(2*n))/d
    h = z*np.sqrt(p*(1-p)/n + z*z/(4*n*n))/d
    return (100*max(c-h, 0), 100*min(c+h, 1))


def score(qs, seeds=3):
    parts = []
    for q in qs:
        tr, te = P[P["q"] < q], P[P["q"] == q].copy()
        if len(tr) < 4000 or len(te) < 400:
            continue
        Xtr, ytr = tr[FEATS].to_numpy(float), tr["Y"].to_numpy()
        Xte = te[FEATS].to_numpy(float)
        ps = np.zeros(len(te))
        for s in range(seeds):
            m = make_pipeline(SimpleImputer(strategy="median"),
                              RandomForestClassifier(n_jobs=-1, random_state=s,
                                                     **RF_KW))
            m.fit(Xtr, ytr)
            ps += m.predict_proba(Xte)[:, 1]
        te["_p"] = ps / seeds
        parts.append(te)
        print(f"    {q} scored", flush=True)
    return pd.concat(parts).reset_index(drop=True)


print("scoring development quarters with the SAME model…", flush=True)
D = score(DEV)
H = pd.read_parquet(OUT_DIR / "accuracy_max2_rf_holdout.parquet")
for F in (D, H):
    F["wk"] = pd.to_datetime(F["dday"]).dt.to_period("W").astype(str)

print(f"\n{'':16}{'DEVELOPMENT (2025Q3-2026Q1)':>34}{'HELD OUT (2026Q2-Q3)':>32}")
print(f"{'gate':<8}{'':8}{'n':>6}{'days':>6}{'acc%':>8}{'cw-acc%':>10}"
      f"{'n':>8}{'days':>6}{'acc%':>8}{'cw-acc%':>10}")
rows = []
for thr in (0.15, 0.20, 0.25, 0.30, 0.35, 0.40, 0.50):
    kd, kh = D[D["_p"] >= thr], H[H["_p"] >= thr]
    if len(kd) < 5 and len(kh) < 5:
        continue
    def cw(K):
        if not len(K):
            return np.nan
        return K.groupby(["symbol", "wk"])["Y"].max().mean() * 100
    print(f"{thr:<8.2f}{'':8}{len(kd):>6}{kd['dday'].nunique():>6}"
          f"{kd['Y'].mean()*100 if len(kd) else np.nan:>7.1f}%{cw(kd):>9.1f}%"
          f"{len(kh):>8}{kh['dday'].nunique():>6}"
          f"{kh['Y'].mean()*100 if len(kh) else np.nan:>7.1f}%{cw(kh):>9.1f}%")
    rows.append({"gate": thr, "dev_n": len(kd), "dev_days": kd["dday"].nunique(),
                 "dev_acc": kd["Y"].mean()*100 if len(kd) else np.nan,
                 "hold_n": len(kh), "hold_days": kh["dday"].nunique(),
                 "hold_acc": kh["Y"].mean()*100 if len(kh) else np.nan})

R = pd.DataFrame(rows)
R.to_csv(OUT_DIR / "gate_validate.csv", index=False)

print("\nCOMBINED (both periods pooled — the honest sample for a gate)")
A = pd.concat([D, H])
print(f"{'gate':<8}{'names':>7}{'coins':>7}{'days':>6}{'acc%':>8}{'95% CI':>15}"
      f"{'coin-wks':>10}{'cw acc%':>9}")
for thr in (0.15, 0.20, 0.25, 0.30, 0.35, 0.40, 0.50):
    K = A[A["_p"] >= thr]
    if len(K) < 8:
        continue
    lo, hi = wilson(int(K["Y"].sum()), len(K))
    cwv = K.groupby(["symbol", "wk"])["Y"].max()
    print(f"{thr:<8.2f}{len(K):>7}{K['symbol'].nunique():>7}"
          f"{K['dday'].nunique():>6}{K['Y'].mean()*100:>7.1f}%"
          f"{f'[{lo:.1f}, {hi:.1f}]':>15}{len(cwv):>10}{cwv.mean()*100:>8.1f}%")

t = A.loc[A.groupby("dday")["_p"].idxmax()]
lo, hi = wilson(int(t["Y"].sum()), len(t))
print(f"\ntop-1 per day, both periods: {t['Y'].mean()*100:.1f}% "
      f"[{lo:.1f}, {hi:.1f}] over {len(t)} days")
A.to_parquet(OUT_DIR / "rf_all_scored.parquet", index=False)
print(f"-> {OUT_DIR / 'gate_validate.csv'}")
