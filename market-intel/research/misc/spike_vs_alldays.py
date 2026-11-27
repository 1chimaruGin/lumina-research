#!/usr/bin/env python3
"""
Is the spike filter helping or hurting? Same model, two universes.

    python spike_vs_alldays.py

Two candidate sets, identical model (tuned forest, 800 trees, leaf 5), identical
walk-forward protocol, identical target:

    SPIKE-POOLED   239,321 candidates, base 4.35%, ~346/day — coins that cleared
                   the volume-spike threshold today or in the last three days
    ALL COIN-DAYS  277,344 candidates, base 4.54%, ~384/day — every coin, every
                   day, with the volume ratio as a continuous feature instead of
                   an entry condition

One caveat is unavoidable and is reported rather than hidden: the all-days set
carries fewer features (no open-interest or positioning series, no spike-cluster
geometry), because those were built around threshold crossings. So if all-days
LOSES, the filter and the missing features are confounded and the test is
inconclusive. If all-days WINS despite the handicap, the conclusion is clean —
and that is the direction the matched base-rate comparison predicts.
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
VENUE = {"n_venues", "n_spot_venues"}


def wilson(k, n, z=1.96):
    if n == 0:
        return (np.nan, np.nan)
    p = k/n; d = 1+z*z/n; c = (p+z*z/(2*n))/d
    h = z*np.sqrt(p*(1-p)/n + z*z/(4*n*n))/d
    return (100*max(c-h, 0), 100*min(c+h, 1))


def evaluate(P, daycol, label, seeds=3):
    EX = {"ix", "symbol", "dday", "day", "entry_i", "entry_ts", "ts", "Y", "q",
          "_p", "dayi", "wk"} | VENUE
    F = [c for c in P.columns
         if c not in EX and pd.api.types.is_numeric_dtype(P[c])]
    quarters = sorted(P["q"].unique())
    parts = []
    for q in quarters[2:]:
        tr, te = P[P["q"] < q], P[P["q"] == q].copy()
        if len(tr) < 4000 or len(te) < 400:
            continue
        # Ratio features can divide by a near-zero denominator and produce
        # inf, which the imputer passes straight through to the forest.
        # NaN is the honest encoding for "undefined here".
        Xtr = np.nan_to_num(tr[F].to_numpy(float), nan=np.nan,
                            posinf=np.nan, neginf=np.nan)
        Xte = np.nan_to_num(te[F].to_numpy(float), nan=np.nan,
                            posinf=np.nan, neginf=np.nan)
        ytr = tr["Y"].to_numpy()
        ps = np.zeros(len(te))
        for s in range(seeds):
            m = make_pipeline(SimpleImputer(strategy="median"),
                              RandomForestClassifier(n_jobs=-1, random_state=s,
                                                     **RF_KW))
            m.fit(Xtr, ytr)
            ps += m.predict_proba(Xte)[:, 1]
        te["_p"] = ps / seeds
        parts.append(te)
        print(f"    {label} {q} done", flush=True)
    S = pd.concat(parts).reset_index(drop=True)
    S["_day"] = S[daycol]
    return S, F


print("=== SPIKE-POOLED universe ===", flush=True)
A = pd.read_parquet(OUT_DIR / "pipev2_C.parquet")
SA, FA = evaluate(A, "dday", "spike")
print("\n=== ALL COIN-DAYS universe ===", flush=True)
B = pd.read_parquet(DATA_DIR / "alldays_dataset.parquet")
SB, FB = evaluate(B, "dayi", "alldays")

print(f"\n{'universe':<18}{'feats':>7}{'cands':>10}{'base%':>8}{'days':>6}"
      f"{'top-1%':>9}{'95% CI':>15}{'lift':>7}")
out = {}
for name, S, F in (("spike-pooled", SA, FA), ("all coin-days", SB, FB)):
    base = S["Y"].mean() * 100
    t = S.loc[S.groupby("_day")["_p"].idxmax()]
    lo, hi = wilson(int(t["Y"].sum()), len(t))
    print(f"{name:<18}{len(F):>7}{len(S):>10,}{base:>7.2f}%{len(t):>6}"
          f"{t['Y'].mean()*100:>8.1f}%{f'[{lo:.1f}, {hi:.1f}]':>15}"
          f"{t['Y'].mean()*100/base:>6.1f}x")
    out[name] = (S, t)

print(f"\nCONFIDENCE GATES, side by side")
print(f"{'gate':<7}{'spike n':>9}{'spike acc':>11}{'  ':<3}"
      f"{'allday n':>10}{'allday acc':>12}")
for thr in (0.20, 0.30, 0.40, 0.50, 0.55):
    ka = SA[SA["_p"] >= thr]; kb = SB[SB["_p"] >= thr]
    if len(ka) < 5 and len(kb) < 5:
        continue
    sa = f"{ka['Y'].mean()*100:.1f}%" if len(ka) >= 5 else "-"
    sb = f"{kb['Y'].mean()*100:.1f}%" if len(kb) >= 5 else "-"
    print(f"{thr:<7.2f}{len(ka):>9}{sa:>11}{'  ':<3}{len(kb):>10}{sb:>12}")

print(f"\nDOES THE SPIKE FLAG MATTER INSIDE THE ALL-DAY UNIVERSE?")
sp = set(zip(A["symbol"], A["ts"]))
SB["was_spike"] = [(s, t) in sp for s, t in zip(SB["symbol"], SB["ts"])]
g = SB.groupby("was_spike")["Y"].agg(["mean", "count"])
for k, r in g.iterrows():
    print(f"  was a spike-day = {bool(k)}:  n={int(r['count']):>7}  "
          f"pumped {r['mean']*100:5.2f}%")
tb = out["all coin-days"][1]
print(f"  of the all-day model's top-1 picks, "
      f"{tb['was_spike'].mean()*100:.0f}% were spike-days")
SB.to_parquet(OUT_DIR / "alldays_scored.parquet", index=False)
print(f"\n-> {OUT_DIR / 'alldays_scored.parquet'}")
