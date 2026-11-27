#!/usr/bin/env python3
"""
Production scorer: rank every coin-day and persist the scores.

    python score_alldays.py

This is the selector as it now stands, isolated from the experiments that
produced it:

    universe   every coin-day (no spike filter — the filter was mildly
               anti-predictive and cost about 8pp of top-1 accuracy)
    features   35, all measured at or before the day's highest relative-volume
               bar, chosen by an explicit allow-list
    model      random forest, 800 trees, min_samples_leaf=5, sqrt subsampling,
               three seeds averaged
    target     does the price gain 50% or more within 7 days of entry
    entry      the bar after the reference bar

Venue counts are excluded deliberately: they are a snapshot of today's exchange
listings applied to two-year-old events, which encodes which coins survived.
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

from sklearn.ensemble import RandomForestClassifier            # noqa: E402
from sklearn.impute import SimpleImputer                       # noqa: E402
from sklearn.pipeline import make_pipeline                     # noqa: E402

from vss.config import DATA_DIR, OUT_DIR                       # noqa: E402

RF_KW = dict(n_estimators=800, min_samples_leaf=5, max_features="sqrt")
EXCLUDE = {"ix", "symbol", "dday", "day", "entry_i", "entry_ts", "ts", "Y",
           "q", "_p", "dayi", "wk", "_day", "was_spike",
           "n_venues", "n_spot_venues"}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seeds", type=int, default=3)
    ap.add_argument("--out", default="alldays_scored.parquet")
    a = ap.parse_args()

    P = pd.read_parquet(DATA_DIR / "alldays_dataset.parquet")
    F = [c for c in P.columns
         if c not in EXCLUDE and pd.api.types.is_numeric_dtype(P[c])]
    quarters = sorted(P["q"].unique())
    print(f"{len(P):,} candidates | {len(F)} features | "
          f"base {P['Y'].mean()*100:.2f}%")
    print(f"scoring quarters {', '.join(quarters[2:])}\n", flush=True)

    parts = []
    for q in quarters[2:]:
        tr, te = P[P["q"] < q], P[P["q"] == q].copy()
        if len(tr) < 4000 or len(te) < 400:
            continue
        # inf from ratio features would pass straight through the imputer
        Xtr = np.nan_to_num(tr[F].to_numpy(float), nan=np.nan,
                            posinf=np.nan, neginf=np.nan)
        Xte = np.nan_to_num(te[F].to_numpy(float), nan=np.nan,
                            posinf=np.nan, neginf=np.nan)
        ytr = tr["Y"].to_numpy()
        ps = np.zeros(len(te))
        for s in range(a.seeds):
            m = make_pipeline(SimpleImputer(strategy="median"),
                              RandomForestClassifier(n_jobs=-1, random_state=s,
                                                     **RF_KW))
            m.fit(Xtr, ytr)
            ps += m.predict_proba(Xte)[:, 1]
        te["_p"] = ps / a.seeds
        parts.append(te)
        t = te.loc[te.groupby("dayi")["_p"].idxmax()]
        print(f"  {q}  {len(te):>7,} scored   top-1 {t['Y'].mean()*100:5.1f}% "
              f"(base {te['Y'].mean()*100:.2f}%)", flush=True)

    S = pd.concat(parts).reset_index(drop=True)
    S.to_parquet(OUT_DIR / a.out, index=False)
    t = S.loc[S.groupby("dayi")["_p"].idxmax()]
    print(f"\noverall top-1: {t['Y'].mean()*100:.1f}% over {len(t)} days "
          f"(base {S['Y'].mean()*100:.2f}%, "
          f"lift {t['Y'].mean()/S['Y'].mean():.1f}x)")
    print(f"-> {OUT_DIR / a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
