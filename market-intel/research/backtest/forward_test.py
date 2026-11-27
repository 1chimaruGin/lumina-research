#!/usr/bin/env python3
"""
The first real forward test: freeze the model, score data it could not have seen.

    python forward_test.py --cutoff 2026-07-28

Every number in this project so far is walk-forward inside a fixed history. The
model never saw its test quarter — but I chose the model family, the
hyperparameters, the feature set and the universe while looking at that same
history, and selection on the evaluation data is the failure mode that produced
two retractions here already.

Six weeks of new data have since arrived. Nothing about the configuration was
tuned on it, because it did not exist when the configuration was fixed:

    universe    every coin-day, no spike filter
    features    35, explicit allow-list
    model       random forest, 800 trees, leaf 5, sqrt subsampling, 3 seeds
    target      price gains >= 50% within 7 days of entry

So the model is trained ONCE on everything up to the cutoff and then scores every
later day without refitting. That is literally what deploying on the cutoff date
would have produced, and it is the only result here that no amount of hindsight
could have flattered.

Only days whose full 7-day forward window is inside the data are scored; the rest
are silently unavailable rather than half-labelled.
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

# The configuration is 800 trees at leaf size 5. Fitted as ONE forest on 280k
# rows that is roughly a 9 GB object and the process gets OOM-killed, so it is
# built as four independent 200-tree forests whose probabilities are averaged.
# That is the same ensemble statistically — a random forest IS an average of
# independent trees — while peak memory is a quarter.
RF_KW = dict(n_estimators=200, min_samples_leaf=5, max_features="sqrt",
             n_jobs=4)
N_CHUNKS = 4
EXCLUDE = {"ix", "symbol", "dday", "day", "entry_i", "entry_ts", "ts", "Y",
           "q", "_p", "dayi", "wk", "_day", "was_spike",
           "n_venues", "n_spot_venues"}


def wilson(k, n, z=1.96):
    if n == 0:
        return (np.nan, np.nan)
    p = k/n; d = 1+z*z/n; c = (p+z*z/(2*n))/d
    h = z*np.sqrt(p*(1-p)/n + z*z/(4*n*n))/d
    return (100*max(c-h, 0), 100*min(c+h, 1))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cutoff", default="2026-07-28",
                    help="last day the model is allowed to learn from")
    ap.add_argument("--seeds", type=int, default=3)
    a = ap.parse_args()

    P = pd.read_parquet(DATA_DIR / "alldays_dataset.parquet")
    F = [c for c in P.columns
         if c not in EXCLUDE and pd.api.types.is_numeric_dtype(P[c])]
    cut = pd.Timestamp(a.cutoff, tz="UTC")
    tr = P[P["day"] <= cut]
    te = P[P["day"] > cut].copy()
    print(f"{len(P):,} candidates | {len(F)} features")
    print(f"TRAIN  {tr['day'].min().date()} .. {tr['day'].max().date()}  "
          f"{len(tr):,} rows, base {tr['Y'].mean()*100:.2f}%")
    print(f"FORWARD{te['day'].min().date()} .. {te['day'].max().date()}  "
          f"{len(te):,} rows, {te['dayi'].nunique()} days, "
          f"base {te['Y'].mean()*100:.2f}%\n", flush=True)
    if te["dayi"].nunique() < 10:
        sys.exit("not enough forward days with resolved labels")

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
        print(f"  forest {s+1}/{N_CHUNKS} fitted "
              f"({(s+1)*RF_KW['n_estimators']} trees total)", flush=True)
    te["_p"] = ps / N_CHUNKS
    te["wk"] = te["day"].dt.to_period("W").astype(str)
    te.to_parquet(OUT_DIR / "forward_scored.parquet", index=False)

    base = te["Y"].mean() * 100
    nd = te["dayi"].nunique()
    print(f"\n{'='*62}\nFORWARD RESULT — {nd} days the model never saw\n{'='*62}")
    print(f"base rate {base:.2f}%\n")
    print("TOP-N PER DAY")
    for n in (1, 2, 3, 5):
        p = te.sort_values("_p", ascending=False).groupby("dayi").head(n)
        lo, hi = wilson(int(p["Y"].sum()), len(p))
        print(f"  top-{n:<3}{p['Y'].mean()*100:>7.1f}%  [{lo:.1f}, {hi:.1f}]"
              f"   lift {p['Y'].mean()*100/base:.1f}x   n={len(p)}")

    print("\nCONFIDENCE GATES")
    print(f"  {'p >=':<7}{'names':>7}{'coins':>7}{'days':>6}{'fires':>7}"
          f"{'acc%':>8}{'95% CI':>15}")
    rows = []
    for thr in (0.15, 0.20, 0.25, 0.30, 0.35, 0.40, 0.50):
        K = te[te["_p"] >= thr]
        if len(K) < 5:
            continue
        lo, hi = wilson(int(K["Y"].sum()), len(K))
        print(f"  {thr:<7.2f}{len(K):>7}{K['symbol'].nunique():>7}"
              f"{K['dayi'].nunique():>6}{100*K['dayi'].nunique()/nd:>6.0f}%"
              f"{K['Y'].mean()*100:>7.1f}%{f'[{lo:.1f}, {hi:.1f}]':>15}")
        rows.append({"gate": thr, "names": len(K), "acc": K["Y"].mean()*100,
                     "lo": lo, "hi": hi, "days": int(K["dayi"].nunique())})
    pd.DataFrame(rows).to_csv(OUT_DIR / "forward_gates.csv", index=False)

    print("\nWEEK BY WEEK (top-1)")
    t1 = te.loc[te.groupby("dayi")["_p"].idxmax()]
    for w, g in t1.groupby("wk"):
        names = ", ".join(g.nlargest(3, "_p")["symbol"].str.replace("USDT", ""))
        print(f"  {w}  n={len(g):>2}  top-1 {g['Y'].mean()*100:>5.1f}%   "
              f"strongest: {names}")

    print("\nBACKTEST SAID vs FORWARD DELIVERED")
    print(f"  backtest, all quarters   top-1 32.2%")
    print(f"  backtest, last 2 qtrs    top-1 ~53%")
    print(f"  FORWARD (never seen)     top-1 {t1['Y'].mean()*100:.1f}% "
          f"on {len(t1)} days")
    print(f"\n-> {OUT_DIR / 'forward_scored.parquet'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
