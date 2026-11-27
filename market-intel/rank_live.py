#!/usr/bin/env python3
"""
The version that can actually fire at the spike.

    python rank_live.py --budget 3

rank_causal.py showed the live *timing* constraint is nearly free.  This is the
other half: the live *feature* constraint.  The regressor as measured uses 46
features, but live/featurize.py computes only 38 of them in the minute a spike
closes -- n_venues, oi_to_vol24, funding, spot_share_24h, btc_ret_1h/24h,
vol24_vs_7d and from_hi30 come from research files that are not on the live
path.  A model that needs them cannot tell you anything at 03:12.

So: retrain on exactly what live can compute, run the same causal rule, and
report what is lost.  If it is small, the live app can ship this today; if it is
large, those eight features have to be plumbed into the live path first.
"""

from __future__ import annotations

import argparse
import json

import numpy as np
import pandas as pd

from rank_causal import causal_picks, summarise
from rank_harness import CAUSAL, EXTRA, FIRST_TEST, day_metrics, load, paired, walk_forward
from vss.config import OUT_DIR

# what live/featurize.py produces in the spike minute (same_min / same_5min are
# live-only and absent from the research table, so they are simply not used here)
LIVE = ("age_days am atr60 best_day_30d buy_share_spike dow from_hi7 has_spot hour "
        "log_price m15 m240 m5 m60 mkt60 n_today pos24 qv qv60_prev qv_share r1 r5 "
        "ret_30d s_body s_cl s_close_pos s_dnw s_hi s_lo s_rng s_upw since_last "
        "sofar trade_usd_spike trades_ratio vol60 z_cl z_rng z_rng_atr").split()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--budget", type=int, default=3)
    a = ap.parse_args()

    P = load("50x")
    full = [f for f in CAUSAL if f in P.columns]
    full += [f for f in EXTRA if f in P.columns and f not in full]
    live = [f for f in LIVE if f in P.columns]
    off = [f for f in full if f not in live]
    print(f"\n  full {len(full)} features   live-computable {len(live)}   "
          f"off the live path: {', '.join(off)}\n")

    P["s_full"] = walk_forward(P, full, "reg")
    P["s_live"] = walk_forward(P, live, "reg")
    T = P[P.month >= FIRST_TEST].copy()

    for name, col in (("full 46f", "s_full"), ("live 39f", "s_live"), ("|move|", "am")):
        m = day_metrics(T, col)
        print(f"  day-ranking  {name:<10} top1 capture {m[1]['capture']:6.1%} "
              f"peak {m[1]['mean_peak']:7.2%}   top3 capture {m[3]['capture']:6.1%} "
              f"peak {m[3]['mean_peak']:7.2%}")

    print(f"\n  causal rule, budget {a.budget}/day (threshold from prior months only)")
    S = T[["symbol", "ts", "date", "month", "max_gain", "peak", "am",
           "s_full", "s_live"]].copy()
    days = S[S.month >= "2026-01"].date.nunique()
    rows = {}
    for name, col in (("full 46f", "s_full"), ("live 39f", "s_live"), ("|move|", "am")):
        rows[name] = summarise(causal_picks(S, col, a.budget), days)
        r = rows[name]
        print(f"    {name:<10} {r['per_day']:4.2f}/day  fired {r['days_fired']:3d}d  "
              f"mean peak {r['mean_peak']:7.2%}  >5% {r['p5']:5.1%}  "
              f">10% {r['p10']:5.1%}  >25% {r['p25']:5.1%}")

    print("\n  what the live feature set costs (paired, per-day top-3 peak)")
    v = paired(T, "s_live", "s_full", 3)
    print(f"    live vs full   {v['diff']:+7.2%}  95% CI [{v['lo']:+.2%}, {v['hi']:+.2%}]"
          f"{'   <- materially worse' if v['hi'] < 0 else '   (no real difference)'}")
    w = paired(T, "s_live", "am", 3)
    print(f"    live vs |move| {w['diff']:+7.2%}  95% CI [{w['lo']:+.2%}, {w['hi']:+.2%}]"
          f"{'   <- still beats it' if w['lo'] > 0 else '   (no longer beats it)'}")

    (OUT_DIR / "rank_live.json").write_text(json.dumps(
        {"live_feats": live, "off_live_path": off, "causal": rows,
         "vs_full": v, "vs_move": w}, indent=1))
    print(f"\n  wrote {OUT_DIR / 'rank_live.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
