#!/usr/bin/env python3
"""
Which spikes should enter the pool at all?

    python filter_study.py

Everything downstream of the filter has been tried and landed in noise: model
family, depth, bagging, seed-averaging, quantile losses, second-stage models,
recency weighting and twelve unused features. The one thing never touched is
the filter itself -- 5m and 1m volume both >= 50x, $300K in the spike minute --
which has been a fixed constant since the project started.

It is not obviously right. A fixed multiple drifts with the market: as the
10-minute baseline rose 75%, the 99.9th percentile of the 1m reading fell from
43x to 32x, so the same filter admits different things in different regimes.

Scanned at 20x/$200K to get a superset, this compares candidate pools on what
actually matters -- not how many spikes they admit, but whether the ones they
admit are more predictable:

  base       share of the pool reaching +20% within 24h
  top1%      after walk-forward scoring, what the top 1% of the pool delivers
  per day    how many candidates, since a tiny pool is not usable

A filter is better only if the model does better ON it, not if it merely
admits more winners.
"""

from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import argparse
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
BIG = 0.20


def load20() -> pd.DataFrame:
    F = pd.read_csv(OUT_DIR / "feat20.csv")
    F["am"] = F.s_cl.abs()
    F["peak"] = F.max_gain.clip(lower=0.0)
    F["month"] = pd.to_datetime(F.ts, unit="ms").dt.strftime("%Y-%m")
    F["d"] = pd.to_datetime(F.ts, unit="ms").dt.date
    return F


def pools(F: pd.DataFrame) -> dict:
    """Each filter is a boolean mask over the same superset, so the comparison
    is like for like -- no filter gets a different universe or period."""
    out = {
        "50x / $300K (shipped)": (F.r5 >= 50) & (F.r1 >= 50) & (F.qv >= 3e5),
        "100x / $300K":          (F.r5 >= 100) & (F.r1 >= 100) & (F.qv >= 3e5),
        "50x / $1M":             (F.r5 >= 50) & (F.r1 >= 50) & (F.qv >= 1e6),
        "20x / $1M":             (F.r5 >= 20) & (F.r1 >= 20) & (F.qv >= 1e6),
        "20x / $300K":           (F.r5 >= 20) & (F.r1 >= 20) & (F.qv >= 3e5),
    }
    # adaptive: the day's most extreme minutes, whatever the absolute multiple.
    # This is the one that does not drift when the market gets busier.
    for n in (15, 25):
        base = (F.r1 >= 20) & (F.qv >= 3e5)
        rank = F[base].groupby("d").r1.rank(ascending=False, method="first")
        keep = pd.Series(False, index=F.index)
        keep.loc[rank[rank <= n].index] = True
        out[f"top {n}/day by 1m"] = keep
    for n in (15, 25):
        base = (F.r1 >= 20) & (F.qv >= 3e5)
        sc = F[base].r1.rank(pct=True) + F[base].s_rng.rank(pct=True)
        rank = sc.groupby(F.loc[base, "d"]).rank(ascending=False, method="first")
        keep = pd.Series(False, index=F.index)
        keep.loc[rank[rank <= n].index] = True
        out[f"top {n}/day by 1m+range"] = keep
    return out


def score_pool(P: pd.DataFrame, feats: list[str]) -> pd.Series:
    s = pd.Series(np.nan, index=P.index, dtype=float)
    for m in sorted(x for x in P.month.unique() if x >= FIRST_TEST):
        tr, te = P.month < m, P.month == m
        if tr.sum() < 400 or not te.any():
            continue
        use = [f for f in feats if P.loc[tr, f].nunique(dropna=True) > 1]
        s[te] = HistGradientBoostingRegressor(
            loss="quantile", quantile=0.90, **GB).fit(
            P.loc[tr, use], np.log1p(P.loc[tr, "peak"])).predict(P.loc[te, use])
    return s


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.parse_args()
    F = load20()
    feats = [f for f in LIVE if f in F.columns]
    days = F.d.nunique()
    print(f"\n  superset: {len(F)} spikes, {days} days, {F.symbol.nunique()} tokens")
    print(f"  base rate of +20% across the whole superset: {(F.peak >= BIG).mean():.2%}\n")

    print(f"  {'filter':<24}{'n':>7}{'per day':>9}{'base >=20%':>12}"
          f"{'top1% n':>9}{'top1% >=20%':>13}{'wilson':>14}{'med peak':>10}")
    res = {}
    for name, mask in pools(F).items():
        P = F[mask].copy()
        if len(P) < 500:
            print(f"  {name:<24}{len(P):>7}  too few")
            continue
        P["s"] = score_pool(P, feats)
        D = P.dropna(subset=["s"])
        if not len(D):
            continue
        # causal top slice: threshold from months before the one judged
        keep = []
        for m in sorted(D.month.unique()):
            pri = D[D.month < m]
            if len(pri) < 600:
                continue
            cur = D[D.month == m]
            keep.append(cur[cur.s >= pri.s.quantile(0.99)])
        K = pd.concat(keep) if keep else D.iloc[:0]
        if len(K) < 10:
            continue
        k = int((K.peak >= BIG).sum())
        lo, hi = wilson(k, len(K))
        res[name] = {"n": int(len(P)), "per_day": len(P)/days,
                     "base": float((P.peak >= BIG).mean()),
                     "top_n": int(len(K)), "top_p20": k/len(K),
                     "lo": lo, "hi": hi, "med": float(K.peak.median())}
        r = res[name]
        print(f"  {name:<24}{r['n']:>7}{r['per_day']:>9.1f}{r['base']:>12.2%}"
              f"{r['top_n']:>9}{r['top_p20']:>13.1%}"
              f"   [{lo:.0%},{hi:.0%}]".ljust(14) + f"{r['med']:>10.2%}")

    (OUT_DIR / "filter_study.json").write_text(json.dumps(res, indent=1, default=float))
    print(f"\n  wrote {OUT_DIR / 'filter_study.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
