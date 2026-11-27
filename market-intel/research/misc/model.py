#!/usr/bin/env python3
"""
A model for spike MAGNITUDE, walked forward by quarter.

    python model.py

Not direction. Everything measured in this project says direction is close to
unpredictable, while magnitude carries real signal -- and with a hard stop the
loss is capped, so knowing "this one is going to move" is worth money on its own.
The target is therefore P(peak >= +20%), which happens 5.5% of the time.

Two rules, both learned the hard way earlier in this project.

ALLOW-LIST, never a deny-list. An exclusion list once let a row-index column
through and fabricated a 77% accuracy that was pure time ordinal. Every feature
used here is named explicitly below, and anything not named cannot enter.

WALK FORWARD, never a random split. The model for a quarter is trained only on
quarters that finished before it. A random K-fold would train on next month and
predict last month, and on a market with regimes that is not a small error.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import roc_auc_score

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from vss.config import OUT_DIR                                 # noqa: E402

# ---- the allow-list. Everything the model may see, and nothing else. --------
FEATS = [
    # the two readings and the size of the bar
    "r5", "r1", "qv",
    # the spike bar's own shape
    "s_hi", "s_lo", "s_cl", "s_rng", "s_body", "s_upw", "s_dnw", "s_close_pos",
    # the same, normalised by what is normal for THIS token
    "z_cl", "z_rng", "z_rng_atr", "vol60", "atr60",
    # momentum going in
    "m5", "m15", "m60", "m240",
    # where price sits in its own range
    "pos24", "from_hi7",
    # liquidity going in
    "qv60_prev", "qv_share",
    # repeat and market state, all cut at or before this spike
    "since_last", "n_today", "sofar", "mkt60",
    # clock
    "hour", "dow",
]
TARGET = 0.20


def main() -> int:
    F = pd.read_csv(OUT_DIR / "feat.csv")
    F["y"] = (F.max_gain >= TARGET).astype(int)
    leak = [c for c in FEATS if c in
            ("max_gain", "min_draw", "end_ret", "worst_pre", "worst_post",
             "peak_min", "bars", "entry", "ts", "y")]
    assert not leak, f"outcome column in the allow-list: {leak}"

    qs = sorted(F.quarter.unique())
    F["score"] = np.nan
    rows = []
    for i, q in enumerate(qs):
        if i < 2:                       # need two finished quarters to train on
            continue
        tr = F[F.quarter.isin(qs[:i])]
        te = F[F.quarter == q]
        m = HistGradientBoostingClassifier(
            max_depth=3, max_iter=250, learning_rate=0.05,
            min_samples_leaf=40, l2_regularization=1.0,
            early_stopping=False, random_state=0)
        m.fit(tr[FEATS], tr.y)
        p = m.predict_proba(te[FEATS])[:, 1]
        F.loc[te.index, "score"] = p
        auc = roc_auc_score(te.y, p) if te.y.nunique() > 1 else float("nan")
        rows.append({"quarter": q, "train": len(tr), "test": len(te),
                     "events": int(te.y.sum()), "auc": float(auc)})
        print(f"  {q}: train {len(tr):>5,} → test {len(te):>4,} "
              f"({int(te.y.sum())} big) AUC {auc:.3f}")

    S = F[F.score.notna()].copy()
    auc = roc_auc_score(S.y, S.score)
    print(f"\npooled out-of-sample AUC {auc:.3f} on {len(S):,} spikes, "
          f"{int(S.y.sum())} big movers")

    # decile lift, the only view that matters for a filter
    S["dec"] = pd.qcut(S.score, 10, labels=False, duplicates="drop")
    dl = S.groupby("dec").agg(n=("y", "size"), rate=("y", "mean"),
                              med=("max_gain", "median")).reset_index()
    base = S.y.mean()
    dl["lift"] = dl.rate/base
    print("\ndecile   n     P(≥+20%)   lift   median peak")
    for r in dl.itertuples():
        print(f"  {int(r.dec)+1:>2}  {r.n:>5,}   {r.rate:>7.1%}  {r.lift:>5.2f}×"
              f"   {r.med:>+7.1%}")

    # how the hand rule compares on the same rows
    hand = ((S.s_cl.abs() >= 0.05) | (S.s_rng >= 0.15))
    top = S.score >= S.score.quantile(1 - hand.mean())
    print(f"\nat equal selectivity ({hand.mean():.0%} of spikes):")
    print(f"  hand rule   P(≥+20%) {S.y[hand].mean():.1%}  captures "
          f"{S.y[hand].sum()/S.y.sum():.0%} of big movers")
    print(f"  model       P(≥+20%) {S.y[top].mean():.1%}  captures "
          f"{S.y[top].sum()/S.y.sum():.0%} of big movers")
    print(f"  both        P(≥+20%) {S.y[hand & top].mean():.1%}  captures "
          f"{S.y[hand & top].sum()/S.y.sum():.0%}  (n={int((hand & top).sum())})")

    F[["ts", "symbol", "quarter", "score", "y"]].to_csv(
        OUT_DIR / "scores.csv", index=False)
    json.dump({"auc": auc, "base": float(base), "quarters": rows,
               "deciles": dl.to_dict("records"),
               "hand": {"share": float(hand.mean()),
                        "rate": float(S.y[hand].mean()),
                        "recall": float(S.y[hand].sum()/S.y.sum())},
               "model": {"share": float(top.mean()),
                         "rate": float(S.y[top].mean()),
                         "recall": float(S.y[top].sum()/S.y.sum())}},
              open(OUT_DIR / "model.json", "w"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
