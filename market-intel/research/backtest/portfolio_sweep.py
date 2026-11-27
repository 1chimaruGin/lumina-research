#!/usr/bin/env python3
"""
Find a configuration that is survivable, not just profitable.

    python portfolio_sweep.py

The honest portfolio run at 20% per trade produced 90-100% drawdowns at every
gate — mathematically profitable at two of them and untradeable at all of them.
Nobody keeps sizing through a 90% drawdown, so a result that requires it is not
a result.

This sweeps stake fraction against the confidence gate and reports both terminal
balance AND max drawdown, so the choice can be made on the pair rather than on
the number that flatters. A row is only interesting if its drawdown is one a
person would actually sit through — call it under 50%.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from portfolio_v2 import resolve, run                         # noqa: E402
from vss.config import OUT_DIR                                # noqa: E402

LEV, TP, CONFIRM, DAYS = 5.0, 0.50, 0.02, 7
COST = 2 * (4.5 + 25.0) / 10_000.0
CAP = 100.0

S = pd.read_parquet(OUT_DIR / "pipev2_C.parquet")
print(f"selector v2 set C | {LEV:g}x | +{CONFIRM:.0%} confirm | TP +{TP:.0%}\n")

cache = {}
rows = []
for gate in (0.30, 0.40, 0.50, 0.60):
    sel = S[S["_p"] >= gate]
    if len(sel) < 15:
        continue
    ev = cache.setdefault(gate, resolve(sel, LEV, TP, CONFIRM, DAYS))
    if len(ev) < 10:
        continue
    yrs = (ev["t_out"].max() - ev["t_in"].min()) / 1000 / 86400 / 365.25
    for frac in (0.02, 0.05, 0.10, 0.15, 0.20):
        for mx_pos in (3, 5, 10):
            bal, taken, missed, dup, mdd, streak = run(
                ev, CAP, LEV, frac, COST, mx_pos)
            cagr = (bal / CAP) ** (1 / max(yrs, 0.1)) - 1 if bal > 0 else -1
            rows.append({"gate": gate, "frac": frac, "max_pos": mx_pos,
                         "trades": taken, "final": bal, "mdd": mdd,
                         "streak": streak, "cagr": cagr, "years": yrs})

R = pd.DataFrame(rows)
R.to_csv(OUT_DIR / "portfolio_sweep.csv", index=False)

print("TERMINAL BALANCE FROM $100  (max drawdown in brackets)")
for gate, g in R.groupby("gate"):
    print(f"\n  gate p>={gate:.2f}   ({int(g['trades'].max())} trades max, "
          f"{g['years'].iloc[0]:.1f} years)")
    print(f"    {'stake':<8}" + "".join(f"{f'{m} open':>20}" for m in (3, 5, 10)))
    for frac, gg in g.groupby("frac"):
        cells = []
        for m in (3, 5, 10):
            r = gg[gg.max_pos == m]
            if r.empty:
                cells.append(f"{'-':>20}")
                continue
            r = r.iloc[0]
            cells.append(f"{r['final']:>12,.0f} [{r['mdd']*100:>3.0f}%]")
        print(f"    {frac:<8.0%}" + "".join(cells))

ok = R[(R["mdd"] < 0.50) & (R["final"] > CAP)].sort_values("final",
                                                           ascending=False)
print(f"\nCONFIGURATIONS WITH DRAWDOWN UNDER 50% AND A PROFIT: {len(ok)}")
if len(ok):
    print(f"  {'gate':<7}{'stake':>7}{'open':>6}{'trades':>8}{'final $':>11}"
          f"{'maxDD':>7}{'CAGR':>10}{'streak':>8}")
    for _, r in ok.head(10).iterrows():
        print(f"  p{r['gate']:<6.2f}{r['frac']:>6.0%}{int(r['max_pos']):>6}"
              f"{int(r['trades']):>8}{r['final']:>11,.0f}{r['mdd']:>6.0%}"
              f"{r['cagr']*100:>9,.0f}%{int(r['streak']):>8}")
    b = ok.iloc[0]
    print(f"\n  best survivable: gate p{b['gate']:.2f}, stake {b['frac']:.0%}, "
          f"max {int(b['max_pos'])} open")
    print(f"    ${CAP:g} -> ${b['final']:,.0f} over {b['years']:.1f} years, "
          f"{int(b['trades'])} trades, {b['mdd']:.0%} drawdown")
else:
    print("  NONE — every profitable configuration requires a drawdown no one "
          "would sit through")
print(f"\n-> {OUT_DIR / 'portfolio_sweep.csv'}")
