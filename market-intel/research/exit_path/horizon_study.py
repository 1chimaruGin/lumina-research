#!/usr/bin/env python3
"""
Is 24 hours the right outcome window?

    python horizon_study.py

Every number in this project measures the peak within 24h of entry. QNT is the
case that questions it: +12.8% inside a day, +143.4% within seven, and the worst
drawdown never went past -1.1%. If that is common, the 24h window is not
measuring the outcome -- it is truncating it, and every model has been trained
to predict a censored target.

Three things are measured, in order:

1. HOW MUCH IS OUTSIDE THE WINDOW. Peak within 1/2/3/5/7 days for every spike,
   and what share of the 7-day peak the 24h number captures.
2. WHERE THE BIG ONES LAND. For spikes that eventually run >=50%, on which day
   did the peak actually happen.
3. WHETHER IT IS PREDICTABLE. The same walk-forward model, trained and judged on
   each horizon. A longer target is only useful if it can be called in advance;
   if AUC collapses, the extra upside is real but unreachable.

Uses the research spike table and the kline store, so entry is the same mid of
the candle after the spike used everywhere else.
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
from scipy.stats import spearmanr

from improve_models import wilson
from rank_harness import FIRST_TEST, GB, load
from rank_live import LIVE
from vss import klines
from vss.config import OUT_DIR

warnings.filterwarnings("ignore")
DAY = 86_400_000
HORIZONS = (1, 2, 3, 5, 7)


def outcomes(P: pd.DataFrame) -> pd.DataFrame:
    """Peak and worst drawdown at each horizon, from the same entry as the
    24h numbers: the mid of the candle after the spike."""
    rows = []
    for sym, g in P.groupby("symbol", sort=False):
        try:
            d = klines.load("um", sym)
        except Exception:                                       # noqa: BLE001
            continue
        if d.empty:
            continue
        ts = d.ts.to_numpy()
        hi, lo = d.high.to_numpy(float), d.low.to_numpy(float)
        for i, t in zip(g.index, g.ts.to_numpy()):
            j = int(np.searchsorted(ts, t))
            if j + 2 >= len(ts) or ts[j] != t:
                continue
            entry = (hi[j + 1] + lo[j + 1])/2.0
            if entry <= 0:
                continue
            r = {"i": i}          # `entry` already exists on P; recomputed here only
            ok = True
            for h in HORIZONS:
                k = int(np.searchsorted(ts, t + h*DAY))
                seg_h, seg_l = hi[j + 2:k], lo[j + 2:k]
                if not len(seg_h):
                    ok = False
                    break
                r[f"pk{h}"] = float(seg_h.max()/entry - 1)
                r[f"dd{h}"] = float(seg_l.min()/entry - 1)
                # when the peak landed, in days
                r[f"tp{h}"] = float((ts[j + 2 + int(np.argmax(seg_h))] - t)/DAY)
            if ok:
                rows.append(r)
    return pd.DataFrame(rows).set_index("i")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="d0", default="2026-01-01")
    a = ap.parse_args()

    P = load("50x")
    P = P[P.date >= a.d0]
    # leave room for the longest horizon to have actually happened
    P = P[P.ts < P.ts.max() - 8*DAY]
    print(f"\n  {len(P)} spikes from {P.date.min()} to {P.date.max()}")
    O = outcomes(P)
    M = P.join(O, how="inner", rsuffix="_h")
    print(f"  {len(M)} with a full 7-day path\n")

    # ---------------------------------------------- 1. outside the window --
    print("  1. HOW MUCH THE 24h WINDOW MISSES")
    print(f"  {'horizon':<10}{'median peak':>13}{'mean':>9}{'>=20%':>8}{'>=50%':>8}"
          f"{'median worst':>14}")
    for h in HORIZONS:
        pk, dd = M[f"pk{h}"], M[f"dd{h}"]
        print(f"  {str(h) + 'd':<10}{pk.median():>13.2%}{pk.mean():>9.2%}"
              f"{(pk >= .20).mean():>8.1%}{(pk >= .50).mean():>8.1%}{dd.median():>14.2%}")
    share = (M.pk1/M.pk7.replace(0, np.nan)).clip(0, 1)
    print(f"\n  the 24h peak captures a median {share.median():.0%} of the 7-day peak")
    print(f"  spikes whose 7d peak is >=2x their 24h peak: "
          f"{(M.pk7 >= 2*M.pk1.clip(lower=0.001)).mean():.1%}")

    # ------------------------------------------------- 2. where they land --
    print("\n  2. WHEN THE PEAK ACTUALLY HAPPENS (7-day window)")
    for lab, sel in (("all spikes", M.index == M.index),
                     ("7d peak >= 20%", M.pk7 >= .20),
                     ("7d peak >= 50%", M.pk7 >= .50)):
        s = M[sel]
        if not len(s):
            continue
        d1 = (s.tp7 <= 1).mean()
        print(f"  {lab:<16} n={len(s):>5}  in day 1 {d1:>6.1%}  "
              f"day 2-3 {((s.tp7 > 1) & (s.tp7 <= 3)).mean():>6.1%}  "
              f"day 4-7 {(s.tp7 > 3).mean():>6.1%}   median day {s.tp7.median():.1f}")

    # -------------------------------------------------- 3. predictability --
    print("\n  3. IS THE LONGER TARGET PREDICTABLE? (same model, per horizon)")
    feats = [f for f in LIVE if f in M.columns]
    M = M.copy()
    print(f"  {'target':<10}{'rho':>8}{'top1% >=20%':>13}{'top1% >=50%':>13}"
          f"{'top1% med peak':>16}")
    out = {}
    for h in HORIZONS:
        col = f"s{h}"
        M[col] = np.nan
        for mo in sorted(x for x in M.month.unique() if x >= FIRST_TEST):
            tr, te = M.month < mo, M.month == mo
            if tr.sum() < 400 or not te.any():
                continue
            use = [f for f in feats if M.loc[tr, f].nunique(dropna=True) > 1]
            y = np.log1p(M.loc[tr, f"pk{h}"].clip(lower=0))
            M.loc[te, col] = HistGradientBoostingRegressor(
                loss="quantile", quantile=0.90, **GB).fit(
                M.loc[tr, use], y).predict(M.loc[te, use])
        D = M.dropna(subset=[col])
        if not len(D):
            continue
        top = D[D[col] >= D[col].quantile(0.99)]
        rho = spearmanr(D[col], D[f"pk{h}"]).statistic
        out[h] = {"rho": float(rho), "n_top": int(len(top)),
                  "p20": float((top[f"pk{h}"] >= .20).mean()),
                  "p50": float((top[f"pk{h}"] >= .50).mean()),
                  "med": float(top[f"pk{h}"].median())}
        print(f"  {str(h) + 'd':<10}{rho:>8.3f}{out[h]['p20']:>13.1%}"
              f"{out[h]['p50']:>13.1%}{out[h]['med']:>16.2%}")

    (OUT_DIR / "horizon_study.json").write_text(json.dumps(
        {"n": int(len(M)), "predict": out,
         "median_share_24h": float(share.median())}, indent=1, default=float))
    M[["symbol", "ts", "date", "month"] + [f"pk{h}" for h in HORIZONS]
      + [f"dd{h}" for h in HORIZONS] + [f"tp{h}" for h in HORIZONS]].to_parquet(
        OUT_DIR / "horizon_outcomes.parquet", index=False)
    print(f"\n  wrote {OUT_DIR / 'horizon_study.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
