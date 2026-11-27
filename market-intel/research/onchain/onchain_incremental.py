#!/usr/bin/env python3
"""
Do the on-chain features add anything the price/volume features do not already say?

    python onchain_incremental.py

Three BSC on-chain features cleared multiplicity against pumped-vs-not:
oc_transfers (t=3.76), oc_common_funder (t=3.42), oc_burst_z (t=2.46). That is
necessary but nowhere near sufficient, because "correlates with pumping" and
"tells us something we did not already know" are different claims. oc_transfers
in particular is plausibly just another view of size and activity — and market
cap, base volume and open interest are already in the model.

So this fits the SAME model twice on the SAME rows and folds, once without the
on-chain block and once with it, and asks whether the second is better. Only the
difference counts.

The sample is small (a few hundred windows on BSC coins), so this uses repeated
stratified CV and reports a paired distribution across seeds rather than one
number. A single split at this n can move several points on nothing at all.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sklearn.ensemble import HistGradientBoostingClassifier   # noqa: E402
from sklearn.metrics import roc_auc_score                     # noqa: E402
from sklearn.model_selection import StratifiedKFold           # noqa: E402

from vss.config import DATA_DIR, OUT_DIR                      # noqa: E402

oc = pd.read_csv(OUT_DIR / "bsc_full.csv", parse_dates=["day"])
base = pd.read_parquet(DATA_DIR / "ml_dataset_depth_all.parquet")
oc["ts"] = oc["ts"].astype("int64")
base["ts"] = base["ts"].astype("int64")

OCC = [c for c in oc.columns if c.startswith("oc_")]
m = base.merge(oc[["symbol", "ts", "win"] + OCC], on=["symbol", "ts"],
               how="inner", suffixes=("", "_oc"))
print(f"{len(m)} events matched with on-chain windows "
      f"({int(m['win'].sum())} pumped >=2x, {m.symbol.nunique()} coins)")

DROP = {"symbol", "day", "ts", "up_first", "pumped", "peak", "trough", "mult",
        "entry", "win", "q", "chain", "base", "excess_peak", "pumped_excess",
        "btc_fwd"}
price = [c for c in base.columns
         if c not in DROP and pd.api.types.is_numeric_dtype(base[c])]
price = [c for c in price if c in m.columns]
y = m["win"].to_numpy()
print(f"{len(price)} price/volume features + {len(OCC)} on-chain features\n")

if y.sum() < 25:
    sys.exit("too few positives for a paired test")


def cv_auc(cols: list[str], seed: int) -> float:
    X = m[cols].to_numpy(dtype=float)
    skf = StratifiedKFold(n_splits=4, shuffle=True, random_state=seed)
    ps = np.zeros(len(y))
    for tr, te in skf.split(X, y):
        g = HistGradientBoostingClassifier(
            max_iter=200, learning_rate=0.06, max_leaf_nodes=15,
            min_samples_leaf=20, l2_regularization=1.0,
            early_stopping=False, random_state=seed)
        g.fit(X[tr], y[tr])
        ps[te] = g.predict_proba(X[te])[:, 1]
    return roc_auc_score(y, ps)


rows = []
for seed in range(12):
    a = cv_auc(price, seed)
    b = cv_auc(price + OCC, seed)
    c = cv_auc(OCC, seed)
    rows.append({"seed": seed, "price_only": a, "price+onchain": b,
                 "onchain_only": c, "delta": b - a})
    print(f"  seed {seed:>2}  price {a:.4f}   +onchain {b:.4f}   "
          f"delta {b-a:+.4f}   (onchain alone {c:.4f})", flush=True)

R = pd.DataFrame(rows)
R.to_csv(OUT_DIR / "onchain_incremental.csv", index=False)
d = R["delta"]
se = d.std(ddof=1) / np.sqrt(len(d))
print(f"\nprice only        AUC {R.price_only.mean():.4f}")
print(f"price + on-chain  AUC {R['price+onchain'].mean():.4f}")
print(f"on-chain alone    AUC {R.onchain_only.mean():.4f}")
print(f"\nDELTA {d.mean():+.4f} +/- {1.96*se:.4f} (95%)   "
      f"positive in {int((d>0).sum())}/{len(d)} seeds")
if d.mean() - 1.96 * se > 0:
    print("-> on-chain ADDS information beyond price/volume")
else:
    print("-> on-chain adds NOTHING beyond price/volume at this sample size")
print(f"-> {OUT_DIR / 'onchain_incremental.csv'}")
