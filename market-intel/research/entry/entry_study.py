#!/usr/bin/env python3
"""
Can we enter nearer the dip instead of at the spike candle?

    python entry_study.py

Entry today is the mid of the candle AFTER the spike. The path then usually
dips before it runs: 93% of spikes trade below that entry at some point before
their peak, median -1.23%. Buying the dip instead would be a materially better
basis -- a 1.2% better entry on a 5% median move is a quarter more return.

The catch is that the dip is only knowable afterwards. A resting limit below
entry is the only way to try for it, and a limit has two costs that a naive
backtest hides:

  MISSES    a limit that does not fill is not a neutral outcome, it is a
            signal you did not take. Every rule here is scored PER SIGNAL,
            with an unfilled signal counting as a failure, never dropped.
  ADVERSE   the spikes that dip to your limit are not a random sample of
  SELECTION spikes. If dipping predicts a weaker run, a limit systematically
            buys the losers and skips the winners.

Both are measured. A limit at -X% is credited with filling only when the path
actually traded at or below -X% BEFORE its peak (`worst_pre <= -X`), which is
exactly the condition under which the fill precedes the run.

Targets are expressed relative to the price actually paid, so the comparison is
like for like: reaching +10% from a -2% limit needs the original entry to reach
only about +7.8%, and the rule is given that credit.
"""

from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import json
import warnings

import numpy as np
import pandas as pd

from improve_models import wilson
from vss.config import OUT_DIR

warnings.filterwarnings("ignore")
LIMITS = [0.0, 0.005, 0.01, 0.015, 0.02, 0.03, 0.05]
TARGETS = (0.10, 0.20)


def load() -> pd.DataFrame:
    P = pd.read_csv(OUT_DIR / "prespike50.csv")
    P["peak"] = P.max_gain.clip(lower=0.0)
    P["date"] = pd.to_datetime(P.ts, unit="ms").dt.strftime("%Y-%m-%d")
    return P.dropna(subset=["peak", "worst_pre"])


def rule(P: pd.DataFrame, x: float, tgt: float) -> dict:
    """Per-signal outcome of resting a limit x below entry."""
    filled = P.worst_pre <= -x if x > 0 else pd.Series(True, index=P.index)
    # target restated against the price actually paid
    need = (1 + tgt)*(1 - x) - 1
    win = filled & (P.peak >= need)
    n = len(P)
    # realised basis improvement on the fills, and the return to the peak
    gain = ((1 + P.peak[filled])/(1 - x) - 1) if x > 0 else P.peak[filled]
    return {"limit": x, "fill": float(filled.mean()),
            "need": need, "per_signal": float(win.mean()),
            "cond": float((P.peak[filled] >= need).mean()) if filled.any() else np.nan,
            "mean_ret": float(gain.mean()) if filled.any() else np.nan,
            "med_ret": float(gain.median()) if filled.any() else np.nan,
            "n_win": int(win.sum()), "n": n}


def main() -> int:
    P = load()
    print(f"\n{len(P)} spikes, {P.date.nunique()} days\n")

    for tgt in TARGETS:
        print(f"=== reaching +{tgt:.0%} FROM THE PRICE PAID, scored per signal ===")
        print(f"  {'limit':<8}{'fill rate':>11}{'needs entry':>13}{'P(win|fill)':>13}"
              f"{'PER SIGNAL':>12}{'wilson':>14}{'mean ret':>10}")
        base = None
        for x in LIMITS:
            r = rule(P, x, tgt)
            lo, hi = wilson(r["n_win"], r["n"])
            if base is None:
                base = r["per_signal"]
            tag = "  <- entry now" if x == 0 else f"  {(r['per_signal']-base)*100:+5.1f}pp"
            print(f"  {('now' if x==0 else f'-{x:.1%}'):<8}{r['fill']:>11.1%}{r['need']:>12.1%}"
                  f"{r['cond']:>13.1%}{r['per_signal']:>12.1%}"
                  f"   [{lo:.1%},{hi:.1%}]".ljust(14) + f"{r['mean_ret']*100:>9.1f}%{tag}")
        print()

    print("=== adverse selection: does dipping predict a weaker run? ===")
    print(f"  {'group':<28}{'n':>6}{'med peak':>10}{'>=10%':>8}{'>=20%':>8}")
    for x in (0.01, 0.02, 0.03, 0.05):
        a = P[P.worst_pre <= -x]
        b = P[P.worst_pre > -x]
        print(f"  dipped {x:.0%}+ before peak{'':<6}{len(a):>6}{a.peak.median()*100:>9.1f}%"
              f"{(a.peak>=.10).mean()*100:>7.1f}%{(a.peak>=.20).mean()*100:>7.1f}%")
        print(f"    did not{'':<19}{len(b):>6}{b.peak.median()*100:>9.1f}%"
              f"{(b.peak>=.10).mean()*100:>7.1f}%{(b.peak>=.20).mean()*100:>7.1f}%")
    print()

    print("=== the oracle bound: what entering exactly at worst_pre would give ===")
    orc = (1 + P.peak)/(1 + P.worst_pre) - 1
    print(f"  entry now        median {P.peak.median()*100:>6.2f}%   mean {P.peak.mean()*100:>6.2f}%"
          f"   >=10% {(P.peak>=.10).mean():>6.1%}")
    print(f"  entry at the dip median {orc.median()*100:>6.2f}%   mean {orc.mean()*100:>6.2f}%"
          f"   >=10% {(orc>=.10).mean():>6.1%}")
    print(f"  the whole prize is {(orc.median()-P.peak.median())*100:.2f}pp of median return,"
          f" and it needs perfect foresight of the dip.\n")
    (OUT_DIR/"entry_study.json").write_text(json.dumps(
        {f"t{t}": [rule(P, x, t) for x in LIMITS] for t in TARGETS}, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
