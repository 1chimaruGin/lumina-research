#!/usr/bin/env python3
"""
What survives when you have to decide at the spike, not at midnight?

    python rank_causal.py --budget 3

rank_harness.py ranks each day's candidates against each other, which means it
has seen the whole day before choosing.  Live, a spike arrives at 03:12 and you
take it or you don't.  This scores the same days under that constraint:

  threshold  set on PRIOR months' out-of-sample scores only, at the quantile
             that would have averaged `budget` picks a day
  take       walk the month in time order, take any spike at or above it,
             at most `budget` a day -- first come, first served
  compare    against the hindsight top-`budget` of the same day (the number
             rank_harness reports, and an upper bound we cannot trade) and
             against taking the day's first `budget` spikes (no selection)

Reads the cached out-of-sample scores, so nothing is retrained here.
"""

from __future__ import annotations

import argparse
import json

import numpy as np
import pandas as pd

from rank_harness import paired  # noqa: F401  (shared bootstrap convention)
from vss.config import OUT_DIR

SCORES = {"regressor": "s_reg", "ranker": "s_rank", "classifier": "s_clf",
          "|move|": "am", "1m reading": "r1"}
FIRST = "2026-01"          # needs at least one prior month of scored rows


def summarise(P: pd.DataFrame, days: int) -> dict:
    if not len(P):
        return {"picks": 0}
    return {"picks": int(len(P)), "per_day": len(P) / days,
            "days_fired": int(P.date.nunique()),
            "mean_peak": float(P.peak.mean()),
            "median_peak": float(P.peak.median()),
            "p5": float((P.max_gain >= 0.05).mean()),
            "p10": float((P.max_gain >= 0.10).mean()),
            "p25": float((P.max_gain >= 0.25).mean())}


def causal_picks(T: pd.DataFrame, col: str, budget: int) -> pd.DataFrame:
    """Threshold from prior months, then first-come-first-served within a day."""
    keep = []
    for m in sorted(T.month.unique()):
        if m < FIRST:
            continue
        prior = T[T.month < m]
        if not len(prior):
            continue
        per_day = len(prior) / prior.date.nunique()
        q = max(0.0, 1.0 - budget / per_day)
        thr = prior[col].quantile(q)
        cur = T[(T.month == m) & (T[col] >= thr)].sort_values("ts")
        keep.append(cur.groupby("date", sort=False).head(budget))
    return pd.concat(keep) if keep else T.iloc[:0]


def hindsight(T: pd.DataFrame, col: str, budget: int) -> pd.DataFrame:
    return (T[T.month >= FIRST].groupby("date", group_keys=False)
             .apply(lambda d: d.nlargest(budget, col, keep="first"),
                    include_groups=True))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--budget", type=int, default=3)
    a = ap.parse_args()
    B = a.budget

    T = pd.read_parquet(OUT_DIR / "rank_scores_50x.parquet")
    W = T[T.month >= FIRST]
    days = W.date.nunique()
    print(f"\n  budget {B}/day   test {W.date.min()} -> {W.date.max()}   "
          f"{len(W)} spikes over {days} days   "
          f"base: mean peak {W.peak.mean():.2%}, >5% {(W.max_gain >= .05).mean():.1%}\n")

    first_n = W.sort_values("ts").groupby("date", sort=False).head(B)
    rows = {"first of day (no selection)": summarise(first_n, days)}
    out, picks = {}, {}
    for name, col in SCORES.items():
        picks[name] = causal_picks(T, col, B)
        rows[f"causal  {name}"] = summarise(picks[name], days)
        rows[f"hindsight {name}"] = summarise(hindsight(T, col, B), days)

    for name, r in rows.items():
        if not r["picks"]:
            print(f"  {name:<28} no picks")
            continue
        print(f"  {name:<28} {r['per_day']:4.2f}/day  fired {r['days_fired']:3d}d  "
              f"mean peak {r['mean_peak']:7.2%}  med {r['median_peak']:6.2%}  "
              f">5% {r['p5']:5.1%}  >10% {r['p10']:5.1%}  >25% {r['p25']:5.1%}")
    out["rows"] = rows

    print("\n  how much the live constraint costs "
          "(same score, causal picks vs hindsight top-k)")
    for name, col in SCORES.items():
        h = rows[f"hindsight {name}"]["mean_peak"]
        c = rows[f"causal  {name}"]["mean_peak"]
        print(f"    {name:<12} hindsight {h:7.2%} -> causal {c:7.2%}   "
              f"{(c - h):+6.2%}  ({c / h - 1:+5.0%})")
        out.setdefault("cost", {})[name] = {"hindsight": h, "causal": c}

    print("\n  paired on days where both fired (causal picks, vs |move|)")
    base = picks["|move|"][["date", "peak", "max_gain"]]
    for name in ("regressor", "ranker", "classifier"):
        A = picks[name][["date", "peak", "max_gain"]]
        common = sorted(set(A.date) & set(base.date))
        # per-day mean peak difference, bootstrapped over the shared days
        da = A[A.date.isin(common)].groupby("date").peak.mean()
        db = base[base.date.isin(common)].groupby("date").peak.mean()
        D = (da - db).to_numpy()
        rng = np.random.default_rng(0)
        boot = D[rng.integers(0, len(D), size=(5000, len(D)))].mean(axis=1)
        v = {"days": len(D), "diff": float(D.mean()),
             "lo": float(np.percentile(boot, 2.5)),
             "hi": float(np.percentile(boot, 97.5))}
        out.setdefault("paired", {})[name] = v
        flag = "   <- beats it" if v["lo"] > 0 else ""
        print(f"    {name:<12} {v['diff']:+7.2%}  "
              f"95% CI [{v['lo']:+.2%}, {v['hi']:+.2%}]  "
              f"on {v['days']} shared days{flag}")

    path = OUT_DIR / f"rank_causal_{B}.json"
    path.write_text(json.dumps(out, indent=1))
    print(f"\n  wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
