#!/usr/bin/env python3
"""
Does the positive expectancy survive contact with reality?

    python profit_robust.py --days 7

profit_eval.py says the top-1 pick earns +2.5% to +6.5% per trade net of costs
while a random spiked coin loses. Before any of that is believed, four things
have to be checked, because each one has killed a result in this repo before:

  QUARTERS   a mean driven by one good quarter is not an edge. Reported per
             quarter, walk-forward.
  TAIL       the median trade LOSES money — the mean is carried by rare large
             winners. If dropping the best few trades erases the edge, the
             strategy is a lottery ticket whose expected value cannot be
             realised without surviving very long losing runs.
  COSTS      these coins are thin by construction (the filter needs only $5k in
             the spike bar). Slippage, not fees, is the term that decides this,
             and the honest question is how much slippage the edge can absorb
             before it dies.
  BOOTSTRAP  t-stats on fat-tailed returns are optimistic. A percentile
             bootstrap makes no normality assumption.

The benchmark is the cohort, never zero: if the sample period was broadly
bullish then buying random spiked coins also made money, and only the DIFFERENCE
belongs to the selector.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ensemble_tune import fire_matrix, fit                  # noqa: E402
from profit_eval import kl, simulate_grid                   # noqa: E402
from vss.config import DATA_DIR, OUT_DIR                    # noqa: E402


def boot(x: np.ndarray, n: int = 4000, seed: int = 7) -> tuple[float, float]:
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(x), size=(n, len(x)))
    means = x[idx].mean(axis=1)
    return float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--sample", type=int, default=64000)
    ap.add_argument("--fee-bps", type=float, default=4.5)
    ap.add_argument("--fund-bps-day", type=float, default=3.0)
    a = ap.parse_args()

    df = pd.read_parquet(DATA_DIR / "ml_dataset_depth_all.parquet")
    if len(df) > a.sample:
        df = df.sample(a.sample, random_state=1)
    df = df.sort_values("ts").reset_index(drop=True)
    df["q"] = df["day"].dt.to_period("Q").astype(str)

    print("labelling…", flush=True)
    lab = simulate_grid(df, [(0.50, 0.0)], a.days, 0, 0, 0)[(0.50, 0.0)]
    df["Y"] = (lab >= 0.499).astype(float)
    df = df[np.isfinite(lab)].reset_index(drop=True)

    quarters = sorted(df["q"].unique())
    picks, cohort = [], []
    for i, q in enumerate(quarters):
        if i < 2:
            continue
        tr, te = df[df["q"] < q], df[df["q"] == q].copy()
        if len(tr) < 3000 or len(te) < 300:
            continue
        cuts, wts, size = fit(tr, tr["Y"].to_numpy(), [0.20], tune=False)
        F = fire_matrix(te, cuts)
        w = np.array([wts.get(c, 0.0) / size.get(c, 1.0) for c in F.columns])
        te["_s"] = F.to_numpy().astype(float) @ w
        te["_fire"] = F.sum(axis=1).to_numpy()
        picks.append(te.sort_values("_s", ascending=False).groupby("day").head(1))
        cohort.append(te)
    P = pd.concat(picks).reset_index(drop=True)
    C = pd.concat(cohort).reset_index(drop=True)
    Pf = P[P["_fire"] >= 7].reset_index(drop=True)

    RULE = (0.50, 0.20)          # solid t, not the grid's cherry-picked max
    sets = {"top-1": P, "top-1 fire>=7": Pf}

    print(f"\nrule: TP +{RULE[0]:.0%} / SL -{RULE[1]:.0%}, {a.days}d horizon\n")

    # ── 1. per quarter ───────────────────────────────────────────────────
    print("PER QUARTER (net %, slip 25bp/side)")
    base_r = simulate_grid(C, [RULE], a.days, a.fee_bps, 25.0,
                           a.fund_bps_day)[RULE]
    C["_r"] = base_r
    out = {}
    for lab_, X in sets.items():
        X = X.copy()
        X["_r"] = simulate_grid(X, [RULE], a.days, a.fee_bps, 25.0,
                                a.fund_bps_day)[RULE]
        out[lab_] = X
        g = X.groupby("q")["_r"].agg(["mean", "count"])
        cg = C.groupby("q")["_r"].mean()
        print(f"  {lab_}")
        for q in g.index:
            print(f"    {q}  n={int(g.at[q,'count']):>3}  "
                  f"{g.at[q,'mean']*100:+7.2f}%   cohort {cg.get(q,np.nan)*100:+6.2f}%"
                  f"   edge {(g.at[q,'mean']-cg.get(q,np.nan))*100:+6.2f}pp")
        pos = int((g["mean"].to_numpy() > 0).sum())
        print(f"    -> positive in {pos}/{len(g)} quarters")

    # ── 2. tail dependence ───────────────────────────────────────────────
    print("\nTAIL DEPENDENCE (mean net % after dropping the best k trades)")
    for lab_, X in out.items():
        r = np.sort(X["_r"].dropna().to_numpy())[::-1]
        line = "  ".join(f"drop{k}: {r[k:].mean()*100:+6.2f}%"
                         for k in (0, 1, 3, 5, 10))
        print(f"  {lab_:<15} {line}")

    # ── 3. cost sensitivity ──────────────────────────────────────────────
    print("\nCOST SENSITIVITY (mean net %, by slippage per side)")
    slips = [0, 10, 25, 50, 75, 100, 150]
    hdr = "".join(f"{s:>9}bp" for s in slips)
    print(f"  {'set':<15}{hdr}")
    for lab_, X in sets.items():
        res = {s: simulate_grid(X, [RULE], a.days, a.fee_bps, float(s),
                                a.fund_bps_day)[RULE] for s in slips}
        row = "".join(f"{np.nanmean(res[s])*100:>+10.2f}" for s in slips)
        print(f"  {lab_:<15}{row}")
        dead = [s for s in slips if np.nanmean(res[s]) <= 0]
        print(f"  {'':<15}-> turns negative at "
              f"{dead[0] if dead else '>150'}bp per side")

    # ── 4. bootstrap ─────────────────────────────────────────────────────
    print("\nBOOTSTRAP 95% CI on mean net return (slip 25bp/side)")
    for lab_, X in out.items():
        r = X["_r"].dropna().to_numpy()
        lo, hi = boot(r)
        print(f"  {lab_:<15} n={len(r):>4}  mean {r.mean()*100:+6.2f}%  "
              f"CI [{lo*100:+6.2f}, {hi*100:+6.2f}]  "
              f"{'CLEARS 0' if lo > 0 else 'includes 0'}")
    rc = C["_r"].dropna().to_numpy()
    lo, hi = boot(rc)
    print(f"  {'cohort':<15} n={len(rc):>4}  mean {rc.mean()*100:+6.2f}%  "
          f"CI [{lo*100:+6.2f}, {hi*100:+6.2f}]")

    pd.concat([v.assign(set=k) for k, v in out.items()]).to_csv(
        OUT_DIR / "profit_robust.csv", index=False)
    print(f"\n-> {OUT_DIR / 'profit_robust.csv'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
