#!/usr/bin/env python3
"""
Where should the dollar-volume floor and ceiling sit?

    python floor_grid.py

The floor has been $300K per venue since the project started and was never
chosen -- it was inherited. A band scan said the cut is one band too high:
200-300K reaches +10% as often as 300-500K, so a $200K floor would buy ~52%
more candidates at the same hit rate. That was a BASE RATE argument on a
140-symbol sample, which is not enough to change the pipeline on.

A candidate pool is only better if the MODEL RANKS BETTER ON IT. More winners
in the pool is worthless if they are the ones the scorer cannot pick out. So
every pool here is scored walk-forward with the same features and the same
quantile model, and judged on what the top slice delivers -- not on how many
movers it contains.

A ceiling is tested too, which the band scan suggested is a bad idea (the >$1M
band had the BEST hit rate at 18.7%) but which has never actually been tried.
The hypothesis worth killing: very large spikes are institutional/arbitrage and
already "done", with less room left to run.

Floors and ceilings are masks over ONE superset (50x/50x, qv>=$50K), so no
configuration gets a different universe or period.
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
BIG = 0.20
FLOORS = [50_000, 100_000, 200_000, 300_000, 500_000]
CAPS = [None, 2_000_000, 5_000_000, 20_000_000]


def load() -> pd.DataFrame:
    F = pd.read_csv(OUT_DIR / "feat50lo.csv")
    F["am"] = F.s_cl.abs()
    F["peak"] = F.max_gain.clip(lower=0.0)
    F["month"] = pd.to_datetime(F.ts, unit="ms").dt.strftime("%Y-%m")
    F["d"] = pd.to_datetime(F.ts, unit="ms").dt.date
    return F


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


def top_slice(D: pd.DataFrame, q: float = 0.99) -> pd.DataFrame:
    """Causal: the cut for each month comes from months before it."""
    keep = []
    for m in sorted(D.month.unique()):
        pri = D[D.month < m]
        if len(pri) < 600:
            continue
        cur = D[D.month == m]
        keep.append(cur[cur.s >= pri.s.quantile(q)])
    return pd.concat(keep) if keep else D.iloc[:0]


def judge(F: pd.DataFrame, mask, feats, days: int, name: str) -> dict | None:
    P = F[mask].copy()
    if len(P) < 800:
        return None
    P["s"] = score_pool(P, feats)
    D = P.dropna(subset=["s"])
    if len(D) < 500:
        return None
    out = {"name": name, "n": len(P), "per_day": len(P)/days,
           "base": float((P.peak >= BIG).mean())}
    for q, tag in ((0.99, "t1"), (0.95, "t5")):
        K = top_slice(D, q)
        if len(K) < 10:
            return None
        k = int((K.peak >= BIG).sum())
        lo, hi = wilson(k, len(K))
        out |= {f"{tag}_n": len(K), f"{tag}_p": k/len(K),
                f"{tag}_lo": lo, f"{tag}_hi": hi,
                f"{tag}_per_day": len(K)/days}
    return out


def row(r: dict) -> None:
    print(f"  {r['name']:<26}{r['n']:>7}{r['per_day']:>8.1f}{r['base']:>9.2%}"
          f"{r['t1_p']:>11.1%}   [{r['t1_lo']:.0%},{r['t1_hi']:.0%}]".ljust(13)
          + f"{r['t1_per_day']:>7.2f}{r['t5_p']:>10.1%}{r['t5_per_day']:>7.2f}")


def main() -> int:
    F = load()
    feats = [f for f in LIVE if f in F.columns]
    days = F.d.nunique()
    print(f"\nsuperset: {len(F)} spikes at 50x/50x and >=$50K, "
          f"{days} days, {F.symbol.nunique()} tokens")
    print(f"qv percentiles: " + "  ".join(
        f"p{int(q*100)}=${F.qv.quantile(q)/1000:.0f}K" for q in (.1, .25, .5, .75, .9)))
    hdr = (f"\n  {'pool':<26}{'n':>7}{'/day':>8}{'base20':>9}"
           f"{'top1% >=20%':>11}{'wilson':>14}{'t1/day':>7}{'top5%':>10}{'t5/day':>7}")

    res = {}
    print("\n=== FLOOR (no ceiling) ===" + hdr)
    for f_ in FLOORS:
        r = judge(F, F.qv >= f_, feats, days, f"floor ${f_//1000}K")
        if r:
            res[r["name"]] = r
            row(r)

    print("\n=== CEILING (floor held at $200K) ===" + hdr)
    for c in CAPS:
        m = (F.qv >= 200_000) if c is None else ((F.qv >= 200_000) & (F.qv <= c))
        r = judge(F, m, feats, days,
                  "no ceiling" if c is None else f"cap ${c//1_000_000}M")
        if r:
            res[r["name"]] = r
            row(r)

    print("\n=== FLOOR x spike-range filter (the other open lever) ===" + hdr)
    p50 = F.s_rng.quantile(0.50)
    p70 = F.s_rng.quantile(0.70)
    for f_ in (200_000, 300_000):
        for tag, thr in (("", None), (" +rng p50", p50), (" +rng p70", p70)):
            m = F.qv >= f_
            if thr is not None:
                m = m & (F.s_rng >= thr)
            r = judge(F, m, feats, days, f"${f_//1000}K{tag}")
            if r:
                res[r["name"]] = r
                row(r)

    (OUT_DIR / "floor_grid.json").write_text(json.dumps(res, indent=1, default=float))
    print(f"\nwrote {OUT_DIR/'floor_grid.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
