#!/usr/bin/env python3
"""
Does knowing WHY a spike happened separate what it does next?

    python news_test.py

Joins the Tier 1 announcement history to every spike, strictly causally: only
announcements published BEFORE the spike minute count, so this is a feature a
live system could have had. Then the only question that matters -- do spikes
with a listing, an airdrop, an activity behave differently from unexplained
ones, and by enough to be worth wiring in.

Reported against the base rates the rest of the project uses, with Wilson
intervals, because several event types have few dozen spikes and a point
estimate would flatter them.
"""

from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import json

import numpy as np
import pandas as pd

from improve_models import wilson
from rank_harness import load
from vss.config import DATA_DIR, OUT_DIR

HOURS = (6, 24, 72, 168)


def main() -> int:
    P = load("50x")
    P["coin"] = P.symbol.str.replace("USDT$", "", regex=True)
    N = pd.read_parquet(DATA_DIR / "news/announcements.parquet")
    N = N[N.coin.notna()].copy()
    print(f"\n  {len(P)} spikes over {P.coin.nunique()} coins")
    print(f"  {len(N)} token-naming announcements over {N.coin.nunique()} coins")
    overlap = sorted(set(P.coin) & set(N.coin))
    print(f"  coins in both: {len(overlap)}")

    # strictly causal join: announcement must precede the spike minute
    A = N[["coin", "published_ts", "event_type"]].sort_values("published_ts")
    best = {}
    for h in HOURS:
        win = h*3600*1000
        col_t, col_h = f"ev_{h}h", f"hrs_{h}h"
        P[col_t], P[col_h] = None, np.nan
        for coin, g in P.groupby("coin", sort=False):
            a = A[A.coin == coin]
            if a.empty:
                continue
            ts = a.published_ts.to_numpy()
            for i, s in zip(g.index, g.ts.to_numpy()):
                j = np.searchsorted(ts, s) - 1          # last one strictly before
                if j >= 0 and s - ts[j] <= win:
                    P.at[i, col_t] = a.event_type.iloc[j]
                    P.at[i, col_h] = (s - ts[j])/3600000
        cov = P[col_t].notna().mean()
        print(f"\n  within {h}h before the spike: {P[col_t].notna().sum()} spikes "
              f"({cov:.1%}) have a Tier 1 announcement")
        best[h] = cov

    print("\n  OUTCOMES BY EVENT TYPE (24h window)")
    base_hit = ((P.max_gain > .05) & (P.worst_pre >= -.05)).mean()
    print(f"  base: median peak {P.peak.median():.2%}, "
          f"reach +5% {(P.max_gain >= .05).mean():.1%}, hit {base_hit:.1%}\n")
    print(f"  {'event':<14}{'n':>6}{'median peak':>13}{'mean':>9}{'>=5%':>8}"
          f"{'wilson':>16}{'>=25%':>8}")
    rows = {}
    grp = P.groupby(P.ev_24h.fillna("(none)"))
    for name, g in sorted(grp, key=lambda kv: -len(kv[1])):
        k = int((g.max_gain >= .05).sum())
        lo, hi = wilson(k, len(g))
        ci = f"[{lo:.0%}, {hi:.0%}]"
        rows[name] = {"n": int(len(g)), "median": float(g.peak.median()),
                      "p5": k/len(g), "lo": lo, "hi": hi,
                      "p25": float((g.peak >= .25).mean())}
        print(f"  {name:<14}{len(g):>6}{g.peak.median():>13.2%}{g.peak.mean():>9.2%}"
              f"{k/len(g):>8.1%}{ci:>16}{(g.peak >= .25).mean():>8.1%}")

    print("\n  FRESHNESS (any announcement type, by age at the spike)")
    P["age_b"] = pd.cut(P.hrs_168h, [0, 6, 24, 72, 168],
                        labels=["<6h", "6-24h", "1-3d", "3-7d"])
    for name, g in P.groupby("age_b", observed=True):
        k = int((g.max_gain >= .05).sum())
        lo, hi = wilson(k, len(g))
        print(f"  {str(name):<14}{len(g):>6}{g.peak.median():>13.2%}{g.peak.mean():>9.2%}"
              f"{k/len(g):>8.1%}      [{lo:.0%}, {hi:.0%}]")

    out = {"coverage": best, "by_type": rows,
           "base_p5": float((P.max_gain >= .05).mean())}
    (OUT_DIR / "news_test.json").write_text(json.dumps(out, indent=1, default=float))
    P[["symbol", "coin", "ts", "date", "peak", "max_gain", "worst_pre",
       "ev_24h", "hrs_24h", "ev_168h", "hrs_168h"]].to_parquet(
        OUT_DIR / "news_joined.parquet", index=False)
    print(f"\n  wrote {OUT_DIR / 'news_test.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
