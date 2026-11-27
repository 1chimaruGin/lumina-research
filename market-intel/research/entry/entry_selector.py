#!/usr/bin/env python3
"""
A resting limit as a SELECTOR, not as a way to shave the basis.

    python entry_selector.py

entry_study.py found that every limit loses PER SIGNAL -- but also that there
is no adverse selection at all. The opposite: the deeper a spike dips before
running, the better it runs (dipped 5%+ reaches +10% 32.4% of the time against
14.4% for the rest). So a deep limit fills rarely but the fills are good.

Per-signal is the right metric only if SIGNALS are the scarce resource. They
are not -- there are ~26 a day and the account can hold a handful. Capital is
the constraint, so the rule that matters is: at the same number of trades a
day, which selector gives the better trade?

That makes the limit a direct competitor to the model score, and the fill
condition is causal -- you rest the order on every signal and the market
decides. Nothing is predicted.

Both are measured on return FROM THE PRICE PAID, which is what the account
earns, so a -5% limit needing the spike to reach only +4.5% is not a cheat: it
still earns 10%.

Also measured, because it decides whether this is survivable: how much FURTHER
the price falls below the fill before it turns.
"""

from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import json
import warnings

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor

from improve_models import wilson
from rank_harness import FIRST_TEST, GB
from rank_live import LIVE
from vss.config import OUT_DIR

warnings.filterwarnings("ignore")


def load():
    P = pd.read_csv(OUT_DIR / "prespike50.csv")
    P["am"] = P.s_cl.abs()
    P["peak"] = P.max_gain.clip(lower=0.0)
    P["month"] = pd.to_datetime(P.ts, unit="ms").dt.strftime("%Y-%m")
    P["d"] = pd.to_datetime(P.ts, unit="ms").dt.strftime("%Y-%m-%d")
    return P.dropna(subset=["peak", "worst_pre"])


def score(P):
    s = pd.Series(np.nan, index=P.index, dtype=float)
    for m in sorted(x for x in P.month.unique() if x >= FIRST_TEST):
        tr, te = P.month < m, P.month == m
        if tr.sum() < 400 or not te.any():
            continue
        use = [f for f in LIVE if f in P.columns and P.loc[tr, f].nunique(dropna=True) > 1]
        s[te] = HistGradientBoostingRegressor(loss="quantile", quantile=0.90, **GB).fit(
            P.loc[tr, use], np.log1p(P.loc[tr, "peak"])).predict(P.loc[te, use])
    return s


def row(name, T, tgt, days, extra=""):
    """T is the set of TAKEN trades; return is measured from the price paid."""
    if not len(T):
        return None
    win = int((T.ret >= tgt).sum())
    lo, hi = wilson(win, len(T))
    print(f"  {name:<30}{len(T)/days:>8.2f}{win/len(T):>10.1%}"
          f"   [{lo:.0%},{hi:.0%}]".ljust(13)
          + f"{T.ret.median()*100:>9.1f}%{T.ret.mean()*100:>9.1f}%  {extra}")
    return {"name": name, "per_day": len(T)/days, "hit": win/len(T),
            "lo": lo, "hi": hi, "med": float(T.ret.median())}


def main() -> int:
    P = load()
    P["s"] = score(P)
    D = P.dropna(subset=["s"]).copy()
    days = D.d.nunique()
    print(f"\nwalk-forward scored: {len(D)} spikes over {days} days "
          f"({len(D)/days:.1f}/day)\n")

    out = {}
    for tgt in (0.10, 0.20):
        print(f"=== +{tgt:.0%} from the price paid ===")
        print(f"  {'selector':<30}{'trades/d':>8}{'hit rate':>10}{'wilson':>13}"
              f"{'med ret':>9}{'mean ret':>9}")
        # entering now on everything
        A = D.assign(ret=D.peak)
        out["all_now"] = row("enter now, every signal", A, tgt, days)
        # entering now on the model's top slice -- matched to the limit's count
        for q in (0.95, 0.99):
            T = D[D.s >= D.s.quantile(q)].assign(ret=lambda x: x.peak)
            out[f"model_q{q}"] = row(f"enter now, score top {1-q:.0%}", T, tgt, days)
        # resting limits
        for x in (0.02, 0.03, 0.05, 0.08):
            F = D[D.worst_pre <= -x].copy()
            F["ret"] = (1 + F.peak)/(1 - x) - 1
            # how much further it fell below the fill before turning
            F["after_fill"] = (1 + F.worst_pre)/(1 - x) - 1
            ex = f"further fall below fill: med {F.after_fill.median()*100:.1f}%, p10 {F.after_fill.quantile(.10)*100:.1f}%"
            out[f"limit_{x}"] = row(f"limit -{x:.0%} on every signal", F, tgt, days, ex)
        # limit AND a decent score: does the model add on top of the fill?
        for x in (0.03, 0.05):
            F = D[(D.worst_pre <= -x) & (D.s >= D.s.quantile(0.80))].copy()
            F["ret"] = (1 + F.peak)/(1 - x) - 1
            out[f"limit_{x}_top20"] = row(f"limit -{x:.0%} AND score top 20%", F, tgt, days)
        print()

    print("=== is the limit edge stable, or one good stretch? (-5%, +10% target) ===")
    F = D[D.worst_pre <= -0.05].copy()
    F["ret"] = (1 + F.peak)/0.95 - 1
    A = D.assign(ret=D.peak)
    print(f"  {'month':<10}{'limit n':>9}{'limit hit':>11}{'now hit':>10}{'gap':>9}")
    for m in sorted(F.month.unique()):
        f, a = F[F.month == m], A[A.month == m]
        if len(f) < 10:
            continue
        hf, ha = (f.ret >= .10).mean(), (a.ret >= .10).mean()
        print(f"  {m:<10}{len(f):>9}{hf:>11.1%}{ha:>10.1%}{(hf-ha)*100:>+8.1f}pp")
    (OUT_DIR/"entry_selector.json").write_text(json.dumps(out, indent=1, default=float))
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
