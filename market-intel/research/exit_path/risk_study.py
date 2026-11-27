#!/usr/bin/env python3
"""
What kills a thin edge: the risks that do not show up in a mean return.

    python risk_study.py

The 2h +3/-3 bracket showed +0.95% a trade before any of this. That number is
an average, and an average survives nothing. Five things are measured here,
each chosen because it can turn a positive mean into a negative account:

1. STOP SLIPPAGE. A -3% stop is not a -3% loss. Price can trade through it
   inside the minute. The realistic fill is somewhere between the stop and that
   minute's low, and on a 3% edge the difference is the whole edge.
2. DRAWDOWN AND STREAKS. A 53% win rate still produces long losing runs. The
   question is whether the worst run is survivable at the size you would use.
3. CLUSTERING. Picks that fire in the same minute are one bet, not three. If
   the model concentrates, the real variance is far above the per-trade number.
4. CAPACITY. The spike minute carries $300K-$1M. Position size is bounded by
   what can be pushed without becoming the move.
5. REGIME. The edge was Jul-Sep. Measured as: how long can the strategy go
   without making a new equity high?

Everything is walk-forward and causal, same as the rest of the project.
"""

from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import argparse
import json
import warnings

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier

from rank_harness import FIRST_TEST, GB
from rank_live import LIVE
from vss.config import OUT_DIR

warnings.filterwarnings("ignore")
HI, LO, CL = 0, 1, 2
FEE = 0.0008


def build(H, tp, sl):
    """Label, gross return, and the pessimistic fill if the stop is jumped."""
    F = pd.read_csv(OUT_DIR / "feat50.csv")
    F["i"] = np.arange(len(F))
    F["month"] = pd.to_datetime(F.date).dt.strftime("%Y-%m")
    F["dt"] = pd.to_datetime(F.ts, unit="ms", utc=True)
    A = np.load(OUT_DIR / "feat50_paths.npy", mmap_mode="r")
    y, r, slip, worst_min = (np.full(len(F), np.nan) for _ in range(4))
    for k in range(len(F)):
        P = A[k][:H]
        P = P[~np.isnan(P[:, HI])]
        if not len(P):
            continue
        up = np.where(P[:, HI] >= 1 + tp)[0]
        dn = np.where(P[:, LO] <= 1 - sl)[0]
        tu = up[0] if len(up) else 10**9
        td = dn[0] if len(dn) else 10**9
        if tu < td:
            y[k], r[k], slip[k] = 1.0, tp, 0.0
        elif td < tu:
            # the bar that broke the stop: how far below it did price actually go
            bar_low = float(P[td, LO] - 1)
            y[k], r[k] = 0.0, -sl
            slip[k] = max(0.0, (-sl) - bar_low)     # extra loss if filled at the low
            worst_min[k] = bar_low
        else:
            y[k], r[k], slip[k] = 0.0, float(P[-1, CL] - 1), 0.0
    F["y"], F["ret"], F["slip"], F["stop_low"] = y, r, slip, worst_min
    return F.dropna(subset=["y"]).copy()


def score(D, feats):
    for m in sorted(x for x in D.month.unique() if x >= FIRST_TEST):
        tr, te = D.month < m, D.month == m
        if tr.sum() < 500 or D.y[tr].nunique() < 2 or not te.any():
            continue
        use = [f for f in feats if D.loc[tr, f].nunique(dropna=True) > 1]
        D.loc[te, "s"] = HistGradientBoostingClassifier(**GB).fit(
            D.loc[tr, use], D.y[tr]).predict_proba(D.loc[te, use])[:, 1]
    return D.dropna(subset=["s"]).copy()


def pick(T, rate):
    out = []
    for m in sorted(T.month.unique()):
        pri = T[T.month < m]
        if len(pri) < 800:
            continue
        q = max(0.0, 1.0 - rate/(len(pri)/pri.date.nunique()))
        out.append(T[(T.month == m) & (T.s >= pri.s.quantile(q))])
    return pd.concat(out).sort_values("ts") if out else T.iloc[:0]


def equity(rets):
    eq = np.cumsum(rets)
    peak = np.maximum.accumulate(np.concatenate([[0.0], eq]))[1:]
    dd = eq - peak
    return eq, dd


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hours", type=int, default=2)
    ap.add_argument("--tp", type=float, default=0.03)
    ap.add_argument("--rate", type=float, default=0.5)
    a = ap.parse_args()
    H = a.hours*60

    D = build(H, a.tp, a.tp)
    feats = [f for f in LIVE if f in D.columns]
    T = score(D, feats)
    K = pick(T, a.rate)
    K = K.assign(net=K.ret - FEE)
    days = T.date.nunique()
    print(f"\n  {a.hours}h +{a.tp*100:.0f}/-{a.tp*100:.0f} at {a.rate}/day: "
          f"{len(K)} trades over {days} days, win {K.y.mean():.1%}, "
          f"net EV {K.net.mean():+.3%}")

    # ---------------------------------------------------------- 1. slippage --
    S = K[K.stop_low.notna()]          # only trades that actually hit the stop
    print(f"\n  1. STOP SLIPPAGE ({len(S)} of {len(K)} trades hit the stop)")
    if len(S):
        print(f"     median extra loss if filled at the bar low: {S.slip.median():.2%}")
        print(f"     mean {S.slip.mean():.2%}   p90 {S.slip.quantile(.9):.2%}   "
              f"worst {S.slip.max():.2%}")
        print(f"     stop bar traded >1% through the stop: {(S.slip > 0.01).mean():.1%}"
              f"   >3% through: {(S.slip > 0.03).mean():.1%}")
        for nm, fr in (("stop fills at the stop price", 0.0),
                       ("half the slippage", 0.5), ("fills at the bar low", 1.0)):
            adj = K.net - K.slip.fillna(0.0)*fr
            print(f"     EV if {nm:<28} {adj.mean():+.3%}"
                  f"{'   <- edge gone' if adj.mean() <= 0 else ''}")

    # ------------------------------------------------- 2. drawdown, streaks --
    eq, dd = equity(K.net.to_numpy())
    losses = (K.net < 0).to_numpy()
    run = best = 0
    for x in losses:
        run = run + 1 if x else 0
        best = max(best, run)
    print(f"\n  2. DRAWDOWN AND STREAKS (1 unit per trade, no compounding)")
    print(f"     total {eq[-1]:+.1%} over {len(K)} trades   "
          f"max drawdown {dd.min():.1%}   ({abs(dd.min())/max(K.net.mean(), 1e-9):.0f} "
          f"trades of average profit)")
    print(f"     longest losing streak {best} trades   "
          f"worst single trade {K.net.min():.2%}")
    print(f"     share of total profit from the best 5 trades: "
          f"{K.net.nlargest(5).sum()/max(eq[-1], 1e-9):.0%}")

    # ------------------------------------------------------- 3. clustering --
    same = K.groupby("ts").size()
    day = K.groupby("date").size()
    print(f"\n  3. CLUSTERING")
    print(f"     trades sharing an exact minute: {(same > 1).sum()} minutes, "
          f"up to {same.max()} at once")
    print(f"     busiest day {day.max()} trades; "
          f"{(day >= 3).sum()} days with 3+ ({(day >= 3).sum()/len(day):.0%} of trading days)")
    md = K.groupby("date").net.sum()
    print(f"     worst day {md.min():+.2%}   best day {md.max():+.2%}   "
          f"daily stdev {md.std():.2%}")
    corr = K.groupby("date").net.mean().autocorr() if len(md) > 3 else np.nan
    print(f"     day-to-day autocorrelation of returns: {corr:+.3f}")

    # --------------------------------------------------------- 4. capacity --
    print(f"\n  4. CAPACITY (spike-minute dollar volume of the trades taken)")
    for q in (10, 25, 50, 75):
        print(f"     p{q:<3} ${K.qv.quantile(q/100):>12,.0f}")
    for frac in (0.01, 0.02, 0.05):
        print(f"     at {frac:.0%} of the spike minute: median position "
              f"${K.qv.median()*frac:>9,.0f}, smallest decile "
              f"${K.qv.quantile(.1)*frac:>8,.0f}")

    # ----------------------------------------------------------- 5. regime --
    print(f"\n  5. REGIME")
    bym = K.groupby("month").net.agg(["size", "mean", "sum"])
    for m, r in bym.iterrows():
        print(f"     {m}  n={int(r['size']):>3}  mean {r['mean']:+.3%}  total {r['sum']:+.2%}")
    under = 0
    longest = 0
    peak = 0.0
    for i, v in enumerate(eq):
        if v >= peak:
            peak, under = v, 0
        else:
            under += 1
            longest = max(longest, under)
    print(f"     longest stretch without a new equity high: {longest} trades "
          f"(~{longest/max(len(K)/days, 1e-9):.0f} days)")

    out = {"config": f"{a.hours}h+-{a.tp}", "rate": a.rate, "n": int(len(K)),
           "win": float(K.y.mean()), "net_ev": float(K.net.mean()),
           "max_dd": float(dd.min()), "longest_loss_streak": int(best),
           "slip_median": float(S.slip.median()) if len(S) else None,
           "ev_at_bar_low": float((K.net - K.slip.fillna(0)).mean()),
           "monthly": {m: float(r["mean"]) for m, r in bym.iterrows()}}
    (OUT_DIR / "risk_study.json").write_text(json.dumps(out, indent=1, default=float))
    print(f"\n  wrote {OUT_DIR / 'risk_study.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
