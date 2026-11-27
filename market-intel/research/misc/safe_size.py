#!/usr/bin/env python3
"""
Size from the DISTRIBUTION of drawdowns, not the one we happened to observe.

    python safe_size.py

The chosen configuration showed a 47% max drawdown, which looked tolerable.
Shuffling the order of the same trades says that was luck: the median drawdown
across orderings is 88% and the 95th percentile is total ruin. Terminal value
under fixed-fraction compounding is order-independent, but the path is not, and
the path is what decides whether an account survives to collect the terminal
value.

So stake is chosen against the 95th percentile of the shuffled drawdown
distribution rather than against the single realised path. The question is not
"what did it do" but "what is the worst plausible ordering of exactly these
trades", because next year's ordering is a fresh draw.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from portfolio_v2 import resolve, run                         # noqa: E402
from vss.config import OUT_DIR                                # noqa: E402

LEV, TP, CONFIRM, DAYS, MAXP = 5.0, 0.50, 0.02, 7, 10
CAP, COST = 100.0, 2 * (4.5 + 25.0) / 10_000.0
S = pd.read_parquet(OUT_DIR / "pipev2_C.parquet")
rng = np.random.default_rng(11)

print(f"{LEV:g}x | +{CONFIRM:.0%} confirm | TP +{TP:.0%} | max {MAXP} open")
print(f"{'gate':<7}{'stake':>7}{'trades':>8}{'final $':>11}"
      f"{'DD obs':>8}{'DD med':>8}{'DD p95':>8}{'ruin%':>7}")
rows = []
for gate in (0.40, 0.50, 0.60):
    sel = S[S["_p"] >= gate]
    if len(sel) < 15:
        continue
    ev = resolve(sel, LEV, TP, CONFIRM, DAYS)
    if len(ev) < 10:
        continue
    span = ev["t_out"].to_numpy() - ev["t_in"].to_numpy()
    tin = np.sort(ev["t_in"].to_numpy())
    for frac in (0.01, 0.02, 0.03, 0.05, 0.08, 0.10):
        bal, taken, _, _, mdd_obs, _ = run(ev, CAP, LEV, frac, COST, MAXP)
        dds, ruin = [], 0
        for _ in range(200):
            p = rng.permutation(len(ev))
            sh = ev.iloc[p].copy()
            sh["t_in"] = tin
            sh["t_out"] = tin + span[p]
            b, _, _, _, m, _ = run(sh.sort_values("t_in").reset_index(drop=True),
                                   CAP, LEV, frac, COST, MAXP)
            dds.append(m)
            if b <= CAP * 0.05:
                ruin += 1
        d = np.array(dds)
        print(f"p{gate:<6.2f}{frac:>6.0%}{taken:>8}{bal:>11,.0f}"
              f"{mdd_obs*100:>7.0f}%{np.median(d)*100:>7.0f}%"
              f"{np.percentile(d,95)*100:>7.0f}%{100*ruin/200:>6.0f}%")
        rows.append({"gate": gate, "frac": frac, "trades": taken, "final": bal,
                     "dd_obs": mdd_obs, "dd_med": float(np.median(d)),
                     "dd_p95": float(np.percentile(d, 95)),
                     "ruin_pct": 100 * ruin / 200})
R = pd.DataFrame(rows)
R.to_csv(OUT_DIR / "safe_size.csv", index=False)

safe = R[(R.dd_p95 < 0.50) & (R.ruin_pct == 0) & (R.final > CAP)]
print(f"\nSURVIVABLE (95th-pct drawdown < 50%, zero ruin, profitable): "
      f"{len(safe)}")
if len(safe):
    safe = safe.sort_values("final", ascending=False)
    print(f"  {'gate':<7}{'stake':>7}{'trades':>8}{'final $':>11}{'DD p95':>8}")
    for _, r in safe.iterrows():
        print(f"  p{r['gate']:<6.2f}{r['frac']:>6.0%}{int(r['trades']):>8}"
              f"{r['final']:>11,.0f}{r['dd_p95']*100:>7.0f}%")
    b = safe.iloc[0]
    print(f"\n  RECOMMENDED: gate p>={b['gate']:.2f}, stake {b['frac']:.0%} "
          f"of equity per trade")
    print(f"    ${CAP:g} -> ${b['final']:,.0f}, worst-case drawdown "
          f"{b['dd_p95']*100:.0f}%, no ordering wipes out")
else:
    print("  NONE at these sizes — every profitable setting risks ruin in some "
          "ordering")
print(f"\n-> {OUT_DIR / 'safe_size.csv'}")
