#!/usr/bin/env python3
"""
Which part of the spot gain is real information, and which is a size proxy?

    python spot_decompose.py

Adding spot features lifted walk-forward AUC by +0.0287 and top-1% precision by
+3.0pp — several times any other family tested. But the univariate table says
none of the five continuous spot features separates pumps from non-pumps
(all |t| < 2), while the BINARY `spot_exists` splits the base rate three ways to
one: 7.30% for coins with no Binance spot pair versus 2.41% for coins that have
one.

That is suspicious in a specific way. "No spot pair" is close to a restatement of
"new, small, speculative listing", and the model already has age, market-cap
proxy, base volume and open interest. So the honest question is not whether spot
data helps, but whether it helps for the reason it appears to.

Each group is therefore tested on its own, and `spot_exists` is additionally
tested against a model that keeps every existing size and age feature, so the
comparison is against what we already knew rather than against nothing.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sklearn.ensemble import HistGradientBoostingClassifier   # noqa: E402
from sklearn.metrics import roc_auc_score                     # noqa: E402

from vss.config import DATA_DIR, OUT_DIR                      # noqa: E402

S = pd.read_parquet(DATA_DIR / "spot_features.parquet")
base_df = pd.read_parquet(DATA_DIR / "ml_dataset_depth_all.parquet")
df = base_df.merge(S.drop(columns=["day"]), on=["symbol", "ts"], how="inner")
df = df.sort_values("ts").reset_index(drop=True)
df["q"] = df["day"].dt.to_period("Q").astype(str)
quarters = sorted(df["q"].unique())
CONT = ["spot_qv_share", "spot_spike_ratio", "spot_perp_gap", "basis_bps",
        "spot_lead_1h"]
DROP = {"symbol", "day", "ts", "up_first", "pumped", "peak", "trough", "mult",
        "entry", "win", "q", "chain", "base", "excess_peak", "pumped_excess",
        "btc_fwd", "Y"}
BASE = [c for c in df.columns if c not in DROP and c not in CONT
        and c != "spot_exists" and pd.api.types.is_numeric_dtype(df[c])]
SIZE = [c for c in ("age_days", "mcap_proxy", "base_qv", "oi_usd", "spike_qv")
        if c in df.columns]
print(f"{len(df):,} events | base {df['Y'].mean()*100:.2f}% | "
      f"{len(BASE)} baseline features\n")


def wf(cols):
    ps, ys = [], []
    for i, q in enumerate(quarters):
        if i < 2:
            continue
        tr, te = df[df["q"] < q], df[df["q"] == q]
        if len(tr) < 3000 or len(te) < 300:
            continue
        g = HistGradientBoostingClassifier(
            max_iter=250, learning_rate=0.06, max_leaf_nodes=31,
            min_samples_leaf=60, l2_regularization=1.0,
            early_stopping=True, validation_fraction=0.15, random_state=0)
        g.fit(tr[cols].to_numpy(float), tr["Y"].to_numpy())
        ps.append(g.predict_proba(te[cols].to_numpy(float))[:, 1])
        ys.append(te["Y"].to_numpy())
    y, p = np.concatenate(ys), np.concatenate(ps)
    k = max(int(len(p) * 0.01), 20)
    return roc_auc_score(y, p), y[np.argsort(p)[::-1][:k]].mean() * 100


b, bp = wf(BASE)
print(f"{'model':<34}{'AUC':>9}{'dAUC':>9}{'top1%':>8}")
print(f"{'baseline':<34}{b:>9.4f}{'':>9}{bp:>7.1f}%")
for name, cols in (("+ spot_exists only", ["spot_exists"]),
                   ("+ 5 continuous spot features", CONT),
                   ("+ everything spot", CONT + ["spot_exists"])):
    v, vp = wf(BASE + cols)
    print(f"{name:<34}{v:>9.4f}{v-b:>+9.4f}{vp:>7.1f}%")

# is spot_exists just size/age?
sm, smp = wf(SIZE)
se, sep = wf(SIZE + ["spot_exists"])
print(f"\nIS spot_exists JUST A SIZE PROXY? (model with ONLY size/age features)")
print(f"  {', '.join(SIZE)}")
print(f"  size/age only            AUC {sm:.4f}  top1% {smp:5.1f}%")
print(f"  size/age + spot_exists   AUC {se:.4f}  top1% {sep:5.1f}%   "
      f"delta {se-sm:+.4f}")

print(f"\nPUMP RATE, spot_exists SPLIT WITHIN AGE QUARTILES")
df["ageq"] = pd.qcut(df["age_days"].rank(method="first"), 4, labels=False)
t = df.groupby(["ageq", "spot_exists"])["Y"].agg(["mean", "count"]).unstack()
for q in sorted(df["ageq"].dropna().unique()):
    try:
        n0 = t[("count", 0.0)][q]; n1 = t[("count", 1.0)][q]
        m0 = t[("mean", 0.0)][q] * 100; m1 = t[("mean", 1.0)][q] * 100
        print(f"  age quartile {int(q)+1}: no-spot {m0:5.2f}% (n={int(n0):>5})   "
              f"has-spot {m1:5.2f}% (n={int(n1):>5})   gap {m0-m1:+5.2f}pp")
    except KeyError:
        continue
