#!/usr/bin/env python3
"""
Sizing by score band: what does Kelly say, and does sizing beat a flat stake?

    python research/sizing/band_kelly.py

The bands have very different economics under the +10/-5 rule (0.95+ is
positive, 0.85-0.94 are negative). Multiplicative Kelly-style sizing worked
on BSC; exclusion gates never did. Here:

  1. per band, the empirical payoff distribution and the Kelly fraction
     f* = mean / variance (the small-f approximation that handles timeouts,
     which make the payoff non-binary), estimated CAUSALLY: months < M only
  2. a compounding simulation over the ten months for
       flat      the same stake on every >=0.85 spike
       top-only  the same stake on 0.95+ only
       kelly     stake proportional to the causal f* of the spike's band,
                 scaled so the mean stake equals the flat stake (same average
                 risk, different allocation), half-Kelly also shown
     judged on log growth, max drawdown and the growth per unit of drawdown

No parameter is tuned on the judged month. Band edges are fixed in advance.
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import numpy as np
import pandas as pd

GATE = _pl.Path(__file__).resolve().parents[2] / "data/clm_gate"   # was ../clm/spikes/data_gate
EDGES = [0.85, 0.90, 0.95, 0.97, 0.99, 1.01]
LABELS = ["0.85-0.89", "0.90-0.94", "0.95-0.96", "0.97-0.98", "0.99+"]
STAKE = 0.02            # flat fraction of equity per trade
MIN_HIST = 3            # months of history before a band's f* is trusted


def run(D: pd.DataFrame, stake_col: str) -> dict:
    eq, peak, mdd, path = 1.0, 1.0, 0.0, []
    for r in D.sort_values("ts").itertuples(index=False):
        s = getattr(r, stake_col)
        if s > 0:
            eq *= 1 + s*r.ev
        peak = max(peak, eq); mdd = max(mdd, 1 - eq/peak); path.append(eq)
    g = np.log(eq)
    return {"growth": g, "final": eq, "mdd": mdd, "g_per_dd": g/mdd if mdd > 0 else float("inf"),
            "trades": int((D[stake_col] > 0).sum()), "mean_stake": float(D[stake_col][D[stake_col] > 0].mean())}


def main() -> int:
    D = pd.read_parquet(GATE / "meta.parquet")
    D = D[D.bench >= 0.85].copy()
    D["band5"] = pd.cut(D.bench, EDGES, labels=LABELS, right=False).astype(str)
    months = sorted(D.month.unique())
    print(f"{len(D):,} spikes >= 0.85 over {months[0]}..{months[-1]}\n")

    print("=== per band, full sample (descriptive) ===")
    print(f"  {'band':<10}{'n':>6}{'win%':>7}{'mean EV':>9}{'sd':>7}{'f*=m/v':>9}{'p(stop)':>9}{'p(timeout)':>11}{'mean timeout ret':>17}")
    for b in LABELS:
        g = D[D.band5 == b]
        if len(g) == 0:
            continue
        f = g.ev.mean()/g.ev.var() if g.ev.var() > 0 else 0
        print(f"  {b:<10}{len(g):>6}{g.win.mean()*100:>6.1f}%{g.ev.mean()*100:>+8.2f}%{g.ev.std()*100:>6.2f}%{f:>9.3f}"
              f"{(g.res=='stop').mean()*100:>8.1f}%{(g.res=='timeout').mean()*100:>10.1f}%{g[g.res=='timeout'].ev.mean()*100:>+16.2f}%")
    print("  f* is the full-Kelly fraction of equity per trade; negative means do not trade the band.")

    # causal f* per band per month
    D["fstar"] = np.nan
    for i, M in enumerate(months):
        if i < MIN_HIST:
            continue
        hist = D[D.month < M]
        for b in LABELS:
            h = hist[hist.band5 == b].ev
            if len(h) >= 40 and h.var() > 0:
                D.loc[(D.month == M) & (D.band5 == b), "fstar"] = max(h.mean()/h.var(), 0.0)
    J = D[D.fstar.notna()].copy()                   # judged months only (enough history)
    print(f"\n=== causal Kelly fraction by month (f*, full Kelly) over the judged months {sorted(J.month.unique())[0]}.. ===")
    print(J.pivot_table(index="month", columns="band5", values="fstar", aggfunc="first").round(3).to_string())

    J["flat"] = STAKE
    J["top_only"] = np.where(J.bench >= 0.95, STAKE, 0.0)
    scale = STAKE/J.fstar.mean() if J.fstar.mean() > 0 else 0
    J["kelly"] = J.fstar*scale                      # same mean stake as flat, allocated by f*
    J["half_kelly_abs"] = 0.5*J.fstar               # absolute half-Kelly, no rescaling
    J["kelly_top"] = np.where(J.bench >= 0.95, J.fstar*scale, 0.0)

    print(f"\n=== compounding over the judged months, {len(J):,} spikes (stake = fraction of equity) ===")
    print(f"  {'strategy':<16}{'trades':>7}{'mean stake':>11}{'log growth':>11}{'final x':>9}{'max DD':>8}{'growth/DD':>11}")
    for col, lab in (("flat", "flat 2% on >=0.85"), ("top_only", "flat 2% on 0.95+"), ("kelly", "kelly-proportional (same mean stake)"),
                     ("kelly_top", "kelly-prop, 0.95+ only"), ("half_kelly_abs", "half-Kelly absolute")):
        r = run(J, col)
        print(f"  {lab:<36}{r['trades']:>7}{r['mean_stake']*100:>10.2f}%{r['growth']:>+11.4f}{r['final']:>9.3f}{r['mdd']*100:>7.1f}%{r['g_per_dd']:>11.2f}")
    print("\n  Read growth/DD as the comparison; absolute growth is small because EV per trade is ~0.5%.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
