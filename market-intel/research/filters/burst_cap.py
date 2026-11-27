#!/usr/bin/env python3
"""
Simultaneity: does refusing to pile into a burst improve the picks at equal trades?

    python research/filters/burst_cap.py

The one reproduced defect in selection: spikes that fire with 5+ other coins in
the same minute win 10-11% vs 14-17% solo, and the scorer -- which holds
same_min as an input -- has not learned to discount them. Three pre-specified
re-rankings of the scorer's own percentile, judged at EQUAL trades per day
(the test that killed every base-rate filter):

  cap1   inside each burst (same minute) keep only the best-scored spike; the
         rest are demoted below everything else
  ex5    demote spikes with >= 5 other coins in the same minute
  ex1    demote spikes with any other coin in the same minute

Demotion, not removal, so every arm takes exactly the scorer's trade count:
when the day has nothing else, the demoted spikes are still taken. No model is
fitted, so all ten months are used; stability is read off the monthly signs.
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import numpy as np
import pandas as pd

GATE = _pl.Path(__file__).resolve().parents[2] / "data/clm_gate"   # was ../clm/spikes/data_gate
DAY = 86_400_000
KS = (1, 2, 4)


def picks(df: pd.DataFrame, key: str, k: int) -> pd.DataFrame:
    return df.sort_values(key, ascending=False).groupby("day", sort=False).head(k)


def boot(df: pd.DataFrame, key: str, k: int, n: int = 2000):
    """day bootstrap of mean EV(arm picks) - mean EV(scorer picks)."""
    rng = np.random.default_rng(0); days = df.day.unique()
    a = picks(df, key, k).groupby("day").ev.agg(["sum", "size"])
    s = picks(df, "bench", k).groupby("day").ev.agg(["sum", "size"])
    out = []
    for _ in range(n):
        d = rng.choice(days, len(days), replace=True)
        ea, na = a.loc[d, "sum"].sum(), a.loc[d, "size"].sum()
        es, ns = s.loc[d, "sum"].sum(), s.loc[d, "size"].sum()
        out.append(ea/na - es/ns)
    o = np.array(out); return float(o.mean()), float(np.percentile(o, 2.5)), float(np.percentile(o, 97.5))


def main() -> int:
    meta = pd.read_parquet(GATE / "meta.parquet")
    num = pd.read_parquet(GATE / "numeric.parquet")[["id", "same_min", "same_5min"]]
    D = meta.merge(num, on="id")
    D["day"] = D.ts // DAY
    # arms as re-ranked keys
    best_in_burst = D.groupby("ts").bench.transform("max")
    D["cap1"] = np.where(D.bench >= best_in_burst, D.bench, D.bench - 1)
    D["ex5"] = np.where(D.same_min >= 5, D.bench - 1, D.bench)
    D["ex1"] = np.where(D.same_min >= 1, D.bench - 1, D.bench)
    print(f"{len(D):,} spikes, {D.day.nunique()} days, {D.month.min()}..{D.month.max()}")
    print(f"in a burst (>=1 partner): {(D.same_min>=1).mean()*100:.1f}%   in a 5+ burst: {(D.same_min>=5).mean()*100:.1f}%\n")

    print("=== does the burst effect survive INSIDE the scorer's top picks? (win rate / EV by partners) ===")
    for k in KS:
        p = picks(D, "bench", k)
        b = pd.cut(p.same_min, [-1, 0, 2, 4, 99], labels=["solo", "1-2", "3-4", "5+"])
        t = p.groupby(b, observed=True).agg(n=("win", "size"), win=("win", "mean"), ev=("ev", "mean"))
        print(f"  top {k}/day: " + "  ".join(f"{i}: win {w*100:.0f}% EV {e*100:+.2f}% (n={n})" for i, (n, w, e) in t.iterrows()))

    print("\n=== equal trades/day: re-ranked scorer vs scorer ===")
    print(f"  {'k/day':<6}{'scorer EV/win':>15} | " + " | ".join(f"{a:>26}" for a in ("cap1", "ex5", "ex1")))
    for k in KS:
        s = picks(D, "bench", k); line = f"  {k:<6}{s.ev.mean()*100:>+7.2f}%/{s.win.mean()*100:>4.0f}%   | "
        cells = []
        for arm in ("cap1", "ex5", "ex1"):
            p = picks(D, arm, k); m, lo, hi = boot(D, arm, k)
            changed = (~p.id.isin(s.id)).mean()
            v = "+" if lo > 0 else "-" if hi < 0 else "~"
            cells.append(f"{p.ev.mean()*100:+.2f}%/{p.win.mean()*100:.0f}% {m*100:+.2f}pp[{lo*100:+.2f},{hi*100:+.2f}]{v} {changed*100:.0f}%chg")
        print(line + " | ".join(cells))
    print("  (~ cannot tell apart, + beats scorer, - loses; %chg = share of picks that differ from the scorer's)")

    print("\n=== monthly sign consistency, k=2/day (arm EV - scorer EV, pp) ===")
    rows = []
    for M, g in D.groupby("month"):
        s = picks(g, "bench", 2).ev.mean()
        rows.append({"month": M, **{a: (picks(g, a, 2).ev.mean() - s)*100 for a in ("cap1", "ex5", "ex1")}})
    T = pd.DataFrame(rows).set_index("month").round(2)
    print(T.to_string())
    print("  months >= 0: " + "  ".join(f"{a} {(T[a] >= 0).sum()}/{len(T)}" for a in ("cap1", "ex5", "ex1")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
