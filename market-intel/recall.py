#!/usr/bin/env python3
"""
More calls at the same hit rate: which change actually moves the curve?

    python recall.py

Honest protocol, month by month. For every month from Dec 2025 on, a model is
trained only on months before it and scores that month ("out-of-fold"). For
each TEST month (Apr - Sep 2026) the cut-off is chosen only from earlier months'
out-of-fold scores -- the lowest score whose earlier calls hit the aim with at
least 15 calls -- and then applied to the test month. Nothing about a test month
is used to build or tune its own calls.

Reported per variant: calls, hits, hit rate, and the same counted by DISTINCT
MINUTE, because one market-wide minute produced 10 of 18 calls last time.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import roc_auc_score

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vss.config import OUT_DIR                                 # noqa: E402
from predict5 import FEATS                                     # noqa: E402

WHALE = ["m_n", "m_small_n", "m_bigrel_n", "m_fills_mean", "m_top3_share", "m_buy_share",
         "m_first_to_max_px", "m_first_to_min_px", "m_rate_vs_24h", "m_secs", "m_gini",
         "m_max_vs_med24", "m_burst10"]
MARKET = ["same_min", "same_5min"]
TEST = ["2026-04", "2026-05", "2026-06", "2026-07", "2026-08", "2026-09"]
OOF_FROM = "2025-12"


def load(pool):
    if pool == "100x":
        P = pd.concat([pd.read_csv(OUT_DIR / "prespike.csv"),
                       pd.read_csv(OUT_DIR / "prespike_tail.csv")])
    else:
        P = pd.read_csv(OUT_DIR / "prespike50.csv")
    P = P.drop_duplicates(["symbol", "ts"]).sort_values("ts").reset_index(drop=True)
    P["am"] = P.s_cl.abs()
    P["y"] = (P.max_gain >= 0.05).astype(float)
    P["month"] = pd.to_datetime(P.ts, unit="ms").dt.strftime("%Y-%m")
    # known at the spike minute itself: how many qualifying spikes fired with it
    cnt = P.groupby("ts").size()
    P["same_min"] = P.ts.map(cnt).astype(float)
    tsv = P.ts.to_numpy()
    P["same_5min"] = (np.searchsorted(tsv, tsv, side="right")
                      - np.searchsorted(tsv, tsv - 5*60_000, side="left")).astype(float)
    W = pd.read_csv(OUT_DIR / "whale_minute.csv")[["symbol", "ts"] + WHALE]
    P = P.merge(W, on=["symbol", "ts"], how="left")
    return P


def walk(P, feats, aims=(0.65, 0.70)):
    months = sorted(P.month.unique())
    P = P.copy()
    P["oof"] = np.nan
    for m in months:
        if m < OOF_FROM:
            continue
        tr = P.month < m
        te = P.month == m
        mdl = HistGradientBoostingClassifier(max_depth=3, max_iter=300, learning_rate=0.04,
                                             min_samples_leaf=40, l2_regularization=1.0,
                                             random_state=0)
        mdl.fit(P.loc[tr, feats], P.y[tr])
        P.loc[te, "oof"] = mdl.predict_proba(P.loc[te, feats])[:, 1]
    out = {}
    test = P.month.isin(TEST)
    auc = roc_auc_score(P.y[test], P.oof[test])
    for aim in aims:
        call = np.zeros(len(P), bool)
        cuts = {}
        for m in TEST:
            hist = P[(P.month >= OOF_FROM) & (P.month < m) & P.oof.notna()]
            s, y = hist.oof.to_numpy(), hist.y.to_numpy()
            thr = None
            for th in np.sort(np.unique(s))[::-1]:
                k = s >= th
                if k.sum() >= 15 and y[k].mean() >= aim:
                    thr = th
            cuts[m] = thr
            if thr is not None:
                call |= ((P.month == m) & (P.oof >= thr)).to_numpy()
        c = P[call]
        per = c.groupby("month").y.agg(["size", "mean"])
        mins = c.groupby("ts").y.mean()
        n_mo = len(TEST) - 0.5                     # Sep is half a month
        out[aim] = {"calls": len(c), "per_month": len(c)/n_mo, "hits": int(c.y.sum()),
                    "p": float(c.y.mean()) if len(c) else float("nan"),
                    "minutes": int(c.ts.nunique()),
                    "p_by_minute": float(mins.mean()) if len(mins) else float("nan"),
                    "largest_minute": int(c.groupby("ts").size().max()) if len(c) else 0,
                    "recall": float(c.y.sum()/P.y[test].sum()),
                    "months": {m: (int(per.loc[m, "size"]), float(per.loc[m, "mean"]))
                               for m in per.index},
                    "cuts": {m: (None if v is None else float(v)) for m, v in cuts.items()}}
    return auc, out, float(P.y[test].mean()), int(test.sum())


def main() -> int:
    pools = sys.argv[1:] or ["100x"]
    results = []
    for pool in pools:
        P = load(pool)
        variants = [("base features", FEATS),
                    ("+ same-minute market count", FEATS + MARKET),
                    ("+ trade-level (aggTrades)", FEATS + WHALE),
                    ("+ both", FEATS + MARKET + WHALE)]
        for name, feats in variants:
            if pool != "100x" and "trade-level" in name or (pool != "100x" and "both" in name):
                continue
            auc, out, base, n = walk(P, feats)
            for aim, r in out.items():
                results.append({"pool": pool, "variant": name, "aim": aim, "auc": auc,
                                "base": base, "spikes": n, **r})
                print(f"[{pool}] {name:<30} aim {aim:.0%}  AUC {auc:.3f} | calls {r['calls']:>4} "
                      f"({r['per_month']:.1f}/mo)  hit {r['p']:.0%}  | distinct minutes {r['minutes']:>3} "
                      f"hit/minute {r['p_by_minute']:.0%}  biggest minute {r['largest_minute']} | "
                      f"recall {r['recall']:.1%}  (base {base:.0%}, {n} test spikes)", flush=True)
                print("      by month:", {m: f"{v[0]}@{v[1]:.0%}" for m, v in r["months"].items()})
    prev = OUT_DIR / "recall.json"
    old = json.loads(prev.read_text()) if prev.exists() else []
    old = [r for r in old if r["pool"] not in pools]
    prev.write_text(json.dumps(old + results, default=float))
    return 0


if __name__ == "__main__":
    sys.exit(main())
