#!/usr/bin/env python3
"""
The forest, without the point-in-time venue snapshot.

    python rf_final.py

`n_venues` and `n_spot_venues` are counts of how many exchanges list a coin
TODAY, applied to spikes from up to two years ago. A coin on eleven venues now
may have been on two at the time, so the feature quietly encodes which coins
went on to be widely listed — survivorship, pointing forward.

It is a mild leak rather than a fatal one (|corr| with the label is 0.06), but
the honest move is to measure the model without it and report that number as the
headline, keeping the with-venue figure only as a footnote.

Everything else is unchanged: the tuned forest (800 trees, leaf 5, sqrt feature
subsampling), walk-forward by quarter, three seeds averaged.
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
VENUE = ["n_venues", "n_spot_venues"]
P = pd.read_parquet(OUT_DIR / "pipev2_C.parquet")
EX = {"ix", "symbol", "dday", "entry_i", "entry_ts", "ts", "Y", "q", "_p", "day"}
ALL = [c for c in P.columns if c not in EX and pd.api.types.is_numeric_dtype(P[c])]
CLEAN = [c for c in ALL if c not in VENUE]
quarters = sorted(P["q"].unique())
TEST = quarters[2:]
print(f"{len(P):,} candidates | clean features {len(CLEAN)} "
      f"(dropped {', '.join(VENUE)})")
print(f"test quarters: {', '.join(TEST)}\n", flush=True)


def wilson(k, n, z=1.96):
    if n == 0:
        return (np.nan, np.nan)
    p = k/n; d = 1+z*z/n; c = (p+z*z/(2*n))/d
    h = z*np.sqrt(p*(1-p)/n + z*z/(4*n*n))/d
    return (100*max(c-h, 0), 100*min(c+h, 1))


def score(cols, seeds=3):
    parts = []
    for q in TEST:
        tr, te = P[P["q"] < q], P[P["q"] == q].copy()
        if len(tr) < 4000 or len(te) < 400:
            continue
        Xtr, ytr = tr[cols].to_numpy(float), tr["Y"].to_numpy()
        Xte = te[cols].to_numpy(float)
        ps = np.zeros(len(te))
        for s in range(seeds):
            m = make_pipeline(SimpleImputer(strategy="median"),
                              RandomForestClassifier(n_jobs=-1, random_state=s,
                                                     **RF_KW))
            m.fit(Xtr, ytr)
            ps += m.predict_proba(Xte)[:, 1]
        te["_p"] = ps / seeds
        parts.append(te)
        print(f"  {q} scored ({len(te):,} candidates)", flush=True)
    return pd.concat(parts).reset_index(drop=True)


print("scoring WITHOUT venue features…", flush=True)
S = score(CLEAN)
S["wk"] = pd.to_datetime(S["dday"]).dt.to_period("W").astype(str)
S.to_parquet(OUT_DIR / "rf_final_scored.parquet", index=False)

base = S["Y"].mean() * 100
t = S.loc[S.groupby("dday")["_p"].idxmax()]
lo, hi = wilson(int(t["Y"].sum()), len(t))
print(f"\nbase rate {base:.2f}%  |  {S['dday'].nunique()} decision days")
print(f"TOP-1 PER DAY: {t['Y'].mean()*100:.1f}% [{lo:.1f}, {hi:.1f}]  "
      f"n={len(t)}  lift {t['Y'].mean()*100/base:.1f}x\n")

print("TOP-N PER DAY")
for n in (1, 2, 3, 5):
    p = S.sort_values("_p", ascending=False).groupby("dday").head(n)
    lo, hi = wilson(int(p["Y"].sum()), len(p))
    print(f"  top-{n}: {p['Y'].mean()*100:5.1f}% [{lo:.1f}, {hi:.1f}]  n={len(p)}")

print(f"\nCONFIDENCE GATES — all {len(TEST)} test quarters")
print(f"{'p >=':<7}{'names':>7}{'coins':>7}{'days':>6}{'day%':>7}{'acc%':>8}"
      f"{'95% CI':>15}{'coin-wk':>9}{'cw acc%':>9}")
nd = S["dday"].nunique()
rows = []
for thr in (0.15, 0.20, 0.25, 0.30, 0.35, 0.40, 0.45, 0.50):
    K = S[S["_p"] >= thr]
    if len(K) < 8:
        continue
    lo, hi = wilson(int(K["Y"].sum()), len(K))
    cw = K.groupby(["symbol", "wk"])["Y"].max()
    print(f"{thr:<7.2f}{len(K):>7}{K['symbol'].nunique():>7}"
          f"{K['dday'].nunique():>6}{100*K['dday'].nunique()/nd:>6.0f}%"
          f"{K['Y'].mean()*100:>7.1f}%{f'[{lo:.1f}, {hi:.1f}]':>15}"
          f"{len(cw):>9}{cw.mean()*100:>8.1f}%")
    rows.append({"gate": thr, "names": len(K), "coins": K["symbol"].nunique(),
                 "days": K["dday"].nunique(), "acc": K["Y"].mean()*100,
                 "ci_lo": lo, "ci_hi": hi, "coin_weeks": len(cw),
                 "cw_acc": cw.mean()*100})
pd.DataFrame(rows).to_csv(OUT_DIR / "rf_final_gates.csv", index=False)

print(f"\nPER QUARTER at the gates that matter")
for thr in (0.30, 0.40):
    K = S[S["_p"] >= thr]
    if len(K) < 20:
        continue
    g = K.groupby("q")["Y"].agg(["mean", "count"])
    line = "  ".join(f"{q[-2:]}:{r['mean']*100:.0f}%(n={int(r['count'])})"
                     for q, r in g.iterrows())
    print(f"  p>={thr:.2f}  {line}")
print(f"\n-> {OUT_DIR / 'rf_final_gates.csv'}")
