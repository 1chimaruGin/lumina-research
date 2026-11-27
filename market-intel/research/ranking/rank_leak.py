#!/usr/bin/env python3
"""
Look-ahead audit for the log-peak regressor.

    python rank_leak.py

The code audit says the features are point-in-time: ffill_asof takes the last
row at or before the spike, has_spot asks whether a spot market's FIRST candle
predates the spike, the 24h/7d/30d windows all end at the spike, and sofar /
mkt60 / n_today are running counts over ts-sorted rows.  Two things it cannot
rule out, so they are measured here:

  n_venues      read from a CURRENT venue-count snapshot, not point-in-time --
                a June spike is told how many venues list the coin today
  month edge    a training row on the last day of month m-1 has its outcome
                measured 24h forward, which reaches into test month m

Each variant is bootstrapped against the unmodified model.  A leak that matters
shows up as the audit-clean variant scoring WORSE.
"""

from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import json

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor

from rank_harness import CAUSAL, EXTRA, FIRST_TEST, GB, day_metrics, load, paired
from vss.config import OUT_DIR

DAY_MS = 86_400_000


def run(P: pd.DataFrame, feats: list[str], embargo: bool = False,
        extra_ms: int = 0) -> pd.Series:
    score = pd.Series(np.nan, index=P.index, dtype=float)
    for m in sorted(x for x in P.month.unique() if x >= FIRST_TEST):
        start = pd.Timestamp(m + "-01", tz="UTC").value // 10**6
        tr = P.month < m
        if embargo:
            # drop training rows whose 24h outcome window reaches into the
            # test month, plus any extra gap asked for
            tr &= P.ts + DAY_MS + extra_ms <= start
        te = P.month == m
        if tr.sum() < 500:
            continue
        use = [f for f in feats if P.loc[tr, f].nunique(dropna=True) > 1]
        mdl = HistGradientBoostingRegressor(**GB)
        mdl.fit(P.loc[tr, use], np.log1p(P.loc[tr, "peak"]))
        score[te] = mdl.predict(P.loc[te, use])
    return score


def main() -> int:
    P = load("50x")
    feats = [f for f in CAUSAL if f in P.columns]
    feats += [f for f in EXTRA if f in P.columns and f not in feats]

    variants = {
        "as shipped": (feats, False, 0),
        "drop n_venues": ([f for f in feats if f != "n_venues"], False, 0),
        "embargo 24h": (feats, True, 0),
        "embargo +7d": (feats, True, 7 * DAY_MS),
        "clean (both)": ([f for f in feats if f != "n_venues"], True, 7 * DAY_MS),
        "+ n_today": (feats + ["n_today"], False, 0),
    }
    T = P[P.month >= FIRST_TEST].copy()
    out, cols = {}, {}
    for name, (fs, emb, extra) in variants.items():
        col = "s_" + name.replace(" ", "_").replace("+", "p").replace("(", "").replace(")", "")
        T[col] = run(P, fs, emb, extra)[T.index]
        cols[name] = col
        m = day_metrics(T, col)
        out[name] = m
        print(f"  {name:<15} {len(fs):>2}f   "
              f"top1 capture {m[1]['capture']:6.1%} peak {m[1]['mean_peak']:7.2%}   "
              f"top3 capture {m[3]['capture']:6.1%} peak {m[3]['mean_peak']:7.2%}",
              flush=True)

    print("\n  paired against `as shipped` (per-day top-3 peak, bootstrapped)")
    print("  a real leak would make the clean variants clearly WORSE")
    for name in variants:
        if name == "as shipped":
            continue
        v = paired(T, cols[name], cols["as shipped"], 3)
        out.setdefault("paired", {})[name] = v
        flag = ("   <- worse, look at this" if v["hi"] < 0 else
                "   <- better" if v["lo"] > 0 else "   (no difference)")
        print(f"    {name:<15} {v['diff']:+7.2%}  "
              f"95% CI [{v['lo']:+.2%}, {v['hi']:+.2%}]{flag}")

    path = OUT_DIR / "rank_leak_50x.json"
    path.write_text(json.dumps(out, indent=1, default=float))
    print(f"\n  wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
