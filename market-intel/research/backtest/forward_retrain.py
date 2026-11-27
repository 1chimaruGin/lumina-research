#!/usr/bin/env python3
"""
Forward test with weekly retraining — the realistic deployment.

    python forward_retrain.py

The frozen forward test held one model for five weeks. Real deployment retrains
as data arrives, and staleness is a plausible reason the confidence gate went
flat forward while it worked in backtest: the backtest refit every quarter, so
its probabilities were always produced by a current model.

Here the model is refit at the start of each forward week on everything whose
7-day label has already resolved by then — never on anything still in flight.
That is the strict version: at retrain time T, training data ends at T minus 7
days, because a spike from three days ago does not yet know whether it pumped.

If retraining restores the gate, deployment should retrain and the frozen result
understated things. If the gate stays flat, the model genuinely cannot tell its
good calls from its bad ones, and no schedule fixes that.
"""

from __future__ import annotations

import argparse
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

RF_KW = dict(n_estimators=200, min_samples_leaf=5, max_features="sqrt",
             n_jobs=4)
N_CHUNKS = 4          # 4 x 200 trees == the 800-tree config, quarter the memory
EXCLUDE = {"ix", "symbol", "dday", "day", "entry_i", "entry_ts", "ts", "Y",
           "q", "_p", "dayi", "wk", "_day", "was_spike",
           "n_venues", "n_spot_venues"}


def wilson(k, n, z=1.96):
    if n == 0:
        return (np.nan, np.nan)
    p = k/n; d = 1+z*z/n; c = (p+z*z/(2*n))/d
    h = z*np.sqrt(p*(1-p)/n + z*z/(4*n*n))/d
    return (100*max(c-h, 0), 100*min(c+h, 1))


def fit_predict(tr, te, F):
    Xtr = np.nan_to_num(tr[F].to_numpy(float), nan=np.nan,
                        posinf=np.nan, neginf=np.nan)
    Xte = np.nan_to_num(te[F].to_numpy(float), nan=np.nan,
                        posinf=np.nan, neginf=np.nan)
    ytr = tr["Y"].to_numpy()
    ps = np.zeros(len(te))
    for s in range(N_CHUNKS):
        m = make_pipeline(SimpleImputer(strategy="median"),
                          RandomForestClassifier(random_state=s, **RF_KW))
        m.fit(Xtr, ytr)
        ps += m.predict_proba(Xte)[:, 1]
        del m
        gc.collect()
    return ps / N_CHUNKS


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cutoff", default="2026-07-28")
    ap.add_argument("--label-lag", type=int, default=7,
                    help="days a label needs to resolve")
    a = ap.parse_args()

    P = pd.read_parquet(DATA_DIR / "alldays_dataset.parquet")
    F = [c for c in P.columns
         if c not in EXCLUDE and pd.api.types.is_numeric_dtype(P[c])]
    cut = pd.Timestamp(a.cutoff, tz="UTC")
    fwd = P[P["day"] > cut].copy()
    fwd["wk"] = fwd["day"].dt.to_period("W").astype(str)
    weeks = sorted(fwd["wk"].unique())
    print(f"{len(fwd):,} forward candidates over {fwd['dayi'].nunique()} days, "
          f"{len(weeks)} weeks")
    print(f"retraining at the start of each week, labels lagged "
          f"{a.label_lag}d\n", flush=True)

    parts = []
    for w in weeks:
        te = fwd[fwd["wk"] == w].copy()
        if len(te) < 100:
            continue
        wk_start = te["day"].min()
        train_end = wk_start - pd.Timedelta(days=a.label_lag)
        tr = P[P["day"] <= train_end]
        if len(tr) < 5000:
            continue
        te["_p"] = fit_predict(tr, te, F)
        parts.append(te)
        t = te.loc[te.groupby("dayi")["_p"].idxmax()]
        print(f"  {w}  train<= {train_end.date()} ({len(tr):,} rows)  "
              f"test {len(te):,}  top-1 {t['Y'].mean()*100:5.1f}%", flush=True)

    S = pd.concat(parts).reset_index(drop=True)
    S.to_parquet(OUT_DIR / "forward_retrain_scored.parquet", index=False)
    base = S["Y"].mean() * 100
    nd = S["dayi"].nunique()
    print(f"\n{'='*60}\nWEEKLY RETRAIN — {nd} forward days, base {base:.2f}%\n{'='*60}")
    print("TOP-N PER DAY")
    for n in (1, 3, 5):
        p = S.sort_values("_p", ascending=False).groupby("dayi").head(n)
        lo, hi = wilson(int(p["Y"].sum()), len(p))
        print(f"  top-{n:<3}{p['Y'].mean()*100:>7.1f}%  [{lo:.1f}, {hi:.1f}]"
              f"   lift {p['Y'].mean()*100/base:.1f}x")

    print("\nGATES — frozen vs retrained")
    try:
        Fz = pd.read_parquet(OUT_DIR / "forward_scored.parquet")
    except Exception:                                          # noqa: BLE001
        Fz = None
    print(f"  {'p >=':<7}{'frozen n':>10}{'frozen':>9}{'   ':<3}"
          f"{'retrain n':>10}{'retrain':>9}")
    for thr in (0.20, 0.25, 0.30, 0.35, 0.40):
        kr = S[S["_p"] >= thr]
        kf = Fz[Fz["_p"] >= thr] if Fz is not None else pd.DataFrame()
        sf = f"{kf['Y'].mean()*100:.1f}%" if len(kf) >= 5 else "-"
        sr = f"{kr['Y'].mean()*100:.1f}%" if len(kr) >= 5 else "-"
        print(f"  {thr:<7.2f}{len(kf):>10}{sf:>9}{'   ':<3}{len(kr):>10}{sr:>9}")

    g = S[S["_p"] >= 0.40]
    lo_g = S[(S["_p"] >= 0.15) & (S["_p"] < 0.25)]
    if len(g) >= 5 and len(lo_g) >= 20:
        print(f"\n  high-confidence (p>=0.40) {g['Y'].mean()*100:.1f}%  vs  "
              f"low (0.15-0.25) {lo_g['Y'].mean()*100:.1f}%  "
              f"-> spread {g['Y'].mean()*100 - lo_g['Y'].mean()*100:+.1f}pp")
    print(f"\n-> {OUT_DIR / 'forward_retrain_scored.parquet'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
