#!/usr/bin/env python3
"""
Train the agent's live P(stop) model on the full 24-month pool and save it.

    python research/agent/train_pstop.py

Same rows as agent_policy.py (pool >= 0.85, checkpoints 5..720 min, open under
+15/-15, label = reaches -15% before +15% from here within 24h), built with the
SHARED feature code in live/agent_features.py so the live shadow reproduces
them exactly. Reports the walk-forward AUC on the last three months as a
sanity check against agent_policy.py (0.67 at 5 min -> 0.79 at 12 h), then
fits the final model on everything and writes live/models/agent_pstop.joblib
with the feature list and the pool / checkpoint / bracket settings baked in.
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import json
import warnings

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import roc_auc_score

from live.agent_features import CHECKPOINTS, PATH, checkpoint_features
from predict5 import FEATS
from vss.config import OUT_DIR

warnings.filterwarnings("ignore")
ROOT = _pl.Path(__file__).resolve().parents[2]
GBM = dict(max_depth=3, max_iter=300, learning_rate=0.04, min_samples_leaf=40, l2_regularization=1.0, random_state=0)
UP, DN, DAYB = 0.15, -0.15, 1440
X_COLS = PATH + FEATS + ["pct_period"]


def rows_from_paths():
    z = np.load(OUT_DIR / "agent_paths.npz"); H, L, C, V, pre = z["H"], z["L"], z["C"], z["V"], int(z["pre"])
    P = pd.read_parquet(OUT_DIR / "agent_pool.parquet")
    k0 = pre + 2; pe = P.entry_rel.to_numpy()
    hi = (1 + H[:, k0:])/(1 + pe[:, None]) - 1; lo = (1 + L[:, k0:])/(1 + pe[:, None]) - 1
    cl = (1 + C[:, k0:])/(1 + pe[:, None]) - 1; vol = V[:, k0:]
    out = []
    for i in range(len(P)):
        h24, l24 = hi[i, :DAYB], lo[i, :DAYB]
        if np.isnan(h24).sum() > 40:
            continue
        u = np.flatnonzero(h24 >= UP); d = np.flatnonzero(l24 <= DN)
        fu = u[0] if len(u) else None; fd = d[0] if len(d) else None
        y = int(fd is not None and (fu is None or fd <= fu))
        for t in CHECKPOINTS:
            if (fu is not None and fu < t) or (fd is not None and fd < t):
                continue                                     # already resolved before t
            f = checkpoint_features(hi[i], lo[i], cl[i], vol[i], t)
            if f is None:
                continue
            out.append({"i": i, "month": P.month[i], "y_stop": y, **f})
    R = pd.DataFrame(out).merge(P[["pct_period"] + FEATS].reset_index().rename(columns={"index": "i"}), on="i")
    return R


def main() -> int:
    R = rows_from_paths()
    print(f"{len(R):,} checkpoint rows from {R.i.nunique():,} pool spikes; P(stop) base {R.y_stop.mean()*100:.1f}%")
    months = sorted(R.month.unique())
    print("walk-forward AUC on the last three months (sanity vs agent_policy.py):")
    for M in months[-3:]:
        tr, te = R[R.month < M], R[R.month == M]
        m = HistGradientBoostingClassifier(**GBM).fit(tr[X_COLS].astype(float), tr.y_stop)
        p = m.predict_proba(te[X_COLS].astype(float))[:, 1]
        te2 = te.assign(p=p)
        print(f"  {M}: overall {roc_auc_score(te2.y_stop, te2.p):.3f}   " +
              "  ".join(f"t={int(t)}:{roc_auc_score(g.y_stop, g.p):.2f}" for t, g in te2.groupby('t') if g.y_stop.nunique() > 1))
    final = HistGradientBoostingClassifier(**GBM).fit(R[X_COLS].astype(float), R.y_stop)
    info = {"features": X_COLS, "path_features": PATH, "checkpoints": list(CHECKPOINTS), "pool_pct": 0.85,
            "bracket": {"up": UP, "dn": DN}, "trail": 0.15, "label": "reaches -15% before +15% from checkpoint, 24h",
            "trained_rows": int(len(R)), "trained_through": months[-1], "base_rate": float(R.y_stop.mean()),
            "theta_default": 0.25, "version": "agent-pstop-v1"}
    out = ROOT / "live" / "models" / "agent_pstop.joblib"
    joblib.dump({"model": final, **info}, out)
    (ROOT / "live" / "models" / "agent_pstop.json").write_text(json.dumps(info, indent=1))
    print(f"wrote {out}  ({info['trained_rows']:,} rows through {info['trained_through']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
