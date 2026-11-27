#!/usr/bin/env python3
"""
Volume spike at MINUTE resolution — does it predict the pump 12 hours out?

    python intraday_model.py

The original volume-spike detector fires on daily aggregates: one number per coin
per day, a threshold of 150x the previous bar and 50x a 10-bar average. Measured
against matched controls, that filter turned out to be mildly anti-predictive —
but that is a statement about one extreme threshold on one timescale, not about
volume.

This tests volume spike as a CONTINUOUS, MINUTE-LEVEL quantity, which has never
been done here:

    vol_accel_15m   last 15 minutes of dollar volume vs the 4h run rate
    vol_accel_1h    last hour vs the 24h run rate
    vol_accel_4h    last 4 hours vs the 24h run rate
    qv_vs_med       last hour vs the 24h median minute
    qvmax_ratio     the single biggest minute in the last hour vs that median
    n_big_1h/4h     how many minutes printed 10x the median
    taker_buy_1h    which side was lifting, over the same window

Decision every 4 hours, target +30% within the next 12 hours, entry the minute
after the decision. 1.8M decision points, base rate 0.55%.

The question is not only whether the model works but WHICH features carry it —
so importance is reported for the volume block specifically, and the volume-only
model is fitted alongside the full one.
"""

from __future__ import annotations

import gc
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

VOL = ["vol_accel_15m", "vol_accel_1h", "vol_accel_4h", "qv_vs_med",
       "qvmax_ratio", "n_big_1h", "n_big_4h", "taker_buy_1h", "taker_buy_4h"]
OTHER = ["ret_1h", "ret_4h", "ret_24h", "rvol_1h", "rvol_burst", "range_comp",
         "pos_in_24h", "qv24_usd", "age_days", "hour"]


def wilson(k, n, z=1.96):
    if n == 0:
        return (np.nan, np.nan)
    p = k/n; d = 1+z*z/n; c = (p+z*z/(2*n))/d
    h = z*np.sqrt(p*(1-p)/n + z*z/(4*n*n))/d
    return (100*max(c-h, 0), 100*min(c+h, 1))


D = pd.read_parquet(DATA_DIR / "intraday_dataset.parquet")
D = D.dropna(subset=["Y", "entry"]).reset_index(drop=True)
D["q"] = D["date"].dt.to_period("Q").astype(str)
qs = sorted(D["q"].unique())
print(f"{len(D):,} decision points | base {D['Y'].mean()*100:.2f}% | "
      f"{D['slot'].nunique():,} slots\n", flush=True)

print("UNIVARIATE: do volume-spike features separate pumps?")
print(f"  {'feature':<18}{'pumped':>14}{'others':>14}{'t':>9}")
for c in VOL:
    x = D.loc[D.Y == 1, c].dropna(); y = D.loc[D.Y == 0, c].dropna()
    if len(x) < 100:
        continue
    se = np.sqrt(x.var(ddof=1)/len(x) + y.var(ddof=1)/len(y))
    print(f"  {c:<18}{x.median():>14,.3f}{y.median():>14,.3f}"
          f"{(x.mean()-y.mean())/se if se > 0 else np.nan:>9.1f}")


def run(feats, label, sample=450_000):
    parts = []
    for q in qs[2:]:
        tr, te = D[D["q"] < q], D[D["q"] == q].copy()
        if len(tr) < 50_000 or len(te) < 10_000:
            continue
        if len(tr) > sample:
            tr = pd.concat([tr[tr.Y == 1],
                            tr[tr.Y == 0].sample(
                                min(sample, (tr.Y == 0).sum()), random_state=1)])
        Xtr = np.nan_to_num(tr[feats].to_numpy("float32"), nan=np.nan,
                            posinf=np.nan, neginf=np.nan)
        Xte = np.nan_to_num(te[feats].to_numpy("float32"), nan=np.nan,
                            posinf=np.nan, neginf=np.nan)
        ps = np.zeros(len(te))
        for s in range(2):
            m = make_pipeline(SimpleImputer(strategy="median"),
                              RandomForestClassifier(
                                  n_estimators=150, min_samples_leaf=20,
                                  max_features="sqrt", n_jobs=4, random_state=s))
            m.fit(Xtr, tr["Y"].to_numpy())
            ps += m.predict_proba(Xte)[:, 1]
            del m; gc.collect()
        te["_p"] = ps/2
        parts.append(te)
        print(f"    {label} {q} done", flush=True)
    S = pd.concat(parts).reset_index(drop=True)
    ns = S["slot"].nunique()
    base = S["Y"].mean()*100
    print(f"\n  {label}: {len(S):,} scored, {ns:,} slots, base {base:.2f}%")
    print(f"  {'gate':<7}{'names':>8}{'slots':>7}{'hit%':>8}{'95% CI':>15}"
          f"{'lift':>7}{'per 30d':>9}")
    for thr in (0.05, 0.10, 0.15, 0.20, 0.30):
        K = S[S["_p"] >= thr]
        if len(K) < 20:
            continue
        lo, hi = wilson(int(K["Y"].sum()), len(K))
        print(f"  {thr:<7.2f}{len(K):>8}{K['slot'].nunique():>7}"
              f"{K['Y'].mean()*100:>7.1f}%{f'[{lo:.1f}, {hi:.1f}]':>15}"
              f"{K['Y'].mean()*100/base:>6.1f}x{len(K)/ns*6*30:>9.0f}")
    for n in (1, 3):
        p = S.sort_values("_p", ascending=False).groupby("slot").head(n)
        lo, hi = wilson(int(p["Y"].sum()), len(p))
        print(f"  top-{n}/slot{'':<3}{len(p):>6}{'':>7}{p['Y'].mean()*100:>7.1f}%"
              f"{f'[{lo:.1f}, {hi:.1f}]':>15}{p['Y'].mean()*100/base:>6.1f}x")
    return S


print("\nFULL MODEL (volume + context)")
S = run(VOL + OTHER, "full")
S.to_parquet(OUT_DIR / "intraday_scored.parquet", index=False)
print("\nVOLUME-ONLY MODEL")
_ = run(VOL, "vol-only")

# which features carry it
tr = D[D["q"] < qs[-1]]
tr = pd.concat([tr[tr.Y == 1], tr[tr.Y == 0].sample(300_000, random_state=1)])
m = RandomForestClassifier(n_estimators=150, min_samples_leaf=20,
                           max_features="sqrt", n_jobs=4, random_state=0)
X = np.nan_to_num(tr[VOL+OTHER].to_numpy("float32"), nan=0.0,
                  posinf=0.0, neginf=0.0)
m.fit(X, tr["Y"].to_numpy())
imp = pd.Series(m.feature_importances_, index=VOL+OTHER).sort_values(ascending=False)
print("\nFEATURE IMPORTANCE (volume block marked *)")
for k, v in imp.items():
    print(f"  {'*' if k in VOL else ' '} {k:<18}{v:.4f}")
print(f"\n  volume block total: {imp[VOL].sum():.3f} of 1.000")
print(f"-> {OUT_DIR / 'intraday_scored.parquet'}")
