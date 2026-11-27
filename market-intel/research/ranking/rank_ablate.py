#!/usr/bin/env python3
"""
Which features carry the within-day ranking?

    python rank_ablate.py

Three model families landed within a point of each other in rank_harness.py,
which usually means the feature set is the binding constraint rather than the
loss.  This tests that: same walk-forward, same metric (top-k capture / mean
peak), the log-peak regressor that won there, and the feature set cut up.

  full        everything
  drop X      everything except group X   -- how much does X carry?
  only X      group X alone               -- how far does X get on its own?
  old list    predict5.FEATS, i.e. before this round's additions

Each variant is bootstrapped against `full` day by day, because a difference
that a CI crosses zero on is not a difference.
"""

from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import json

import numpy as np
import pandas as pd

from rank_harness import FIRST_TEST, load, day_metrics, paired, walk_forward
from predict5 import FEATS
from vss.config import OUT_DIR

GROUPS = {
    "shape":    ["s_hi", "s_lo", "s_cl", "s_rng", "s_body", "s_upw", "s_dnw",
                 "s_close_pos", "am", "z_cl", "z_rng", "z_rng_atr"],
    "readings": ["r5", "r1"],
    "volume":   ["qv", "qv60_prev", "qv_share", "vol60", "atr60",
                 "trade_usd_spike", "trades_ratio", "buy_share_spike",
                 "vol24_vs_7d"],
    "momentum": ["m5", "m15", "m60", "m240", "pos24", "from_hi7", "from_hi30",
                 "ret_30d", "best_day_30d"],
    "market":   ["mkt60", "btc_ret_1h", "btc_ret_24h"],
    "time":     ["hour", "dow", "since_last", "sofar"],
    "token":    ["log_price", "age_days", "has_spot", "spot_share_24h",
                 "n_venues"],
    "derivs":   ["oi_to_vol24", "funding"],
}
OLD = [f for f in FEATS if f != "n_today"]


def main() -> int:
    P = load("50x")
    full = [f for g in GROUPS.values() for f in g if f in P.columns]
    flat = [f for g in GROUPS.values() for f in g]
    assert len(flat) == len(set(flat)), "a feature is in two groups"
    missing = [f for f in OLD if f not in flat]
    assert not missing, f"allow-list feature ungrouped: {missing}"

    variants = {"full": full, "old list": [f for f in OLD if f in P.columns]}
    for g in GROUPS:
        variants[f"drop {g}"] = [f for f in full if f not in GROUPS[g]]
    for g in GROUPS:
        variants[f"only {g}"] = [f for f in GROUPS[g] if f in P.columns]

    T = P[P.month >= FIRST_TEST].copy()
    out, cols = {}, {}
    for name, feats in variants.items():
        col = "s_" + name.replace(" ", "_")
        T[col] = walk_forward(P, feats, "reg")[T.index]
        cols[name] = col
        m = day_metrics(T, col)
        out[name] = {"n_feats": len(feats), "metrics": m}
        print(f"  {name:<16} {len(feats):>2}f   "
              f"top1 capture {m[1]['capture']:6.1%} peak {m[1]['mean_peak']:7.2%}   "
              f"top3 capture {m[3]['capture']:6.1%} peak {m[3]['mean_peak']:7.2%}",
              flush=True)

    print("\n  paired against `full` (per-day top-3 peak, bootstrapped)")
    for name in variants:
        if name == "full":
            continue
        v = paired(T, cols[name], cols["full"], 3)
        out[name]["vs_full_top3"] = v
        flag = "   <- hurts" if v["hi"] < 0 else ("   <- helps" if v["lo"] > 0 else "")
        print(f"    {name:<16} {v['diff']:+7.2%}  "
              f"95% CI [{v['lo']:+.2%}, {v['hi']:+.2%}]{flag}")

    path = OUT_DIR / "rank_ablate_50x.json"
    path.write_text(json.dumps(out, indent=1))
    print(f"\n  wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
