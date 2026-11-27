#!/usr/bin/env python3
"""
Getting precision above ~47%: what pre-spike data is left, and does it help?

    python precision_v2.py

Two kinds of candidate, because they fail differently.

NEW INFORMATION — 12 columns already in the feature table that no model has
ever seen. The interesting ones are positioning rather than price: what traders
were HOLDING going into the spike (top-trader long/short ratio, global account
ratio, taker ratio, open interest and its 1h/24h change). Everything the models
use today is derived from price and volume, so this is the only genuinely
independent signal available without new collection.

BETTER USE OF WHAT WE HAVE — formulation, not features:
  regime      separate models per volume band; volume is the one variable with a
              known monotone effect, and one model across all of it has to
              compromise
  agree       require the +5% model AND the size model to both rank it high;
              they are trained on different targets, so agreement is a filter
  abstain     only call inside the score region where the model has been
              reliable on earlier months

Everything is graded on the HIT rule (peak > +5% and never -5% first) at matched
call rates, thresholds from prior months only, Wilson intervals because the top
of the curve is thin.
"""

from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import argparse
import json
import warnings

import numpy as np
import pandas as pd
from sklearn.ensemble import (HistGradientBoostingClassifier,
                              HistGradientBoostingRegressor)
from sklearn.metrics import roc_auc_score

from improve_models import wilson
from precision_study import RATES, curve, label_hit
from rank_harness import FIRST_TEST, GB, load
from rank_live import LIVE
from vss.config import OUT_DIR

warnings.filterwarnings("ignore")

# never seen by any model so far
POSITION = ["oi_usd", "oi_chg_1h", "oi_chg_24h", "top_pos_ratio",
            "global_acct_ratio", "taker_ratio_5m"]
FLOW = ["buy_share_60m", "buy_share_24h", "trade_usd_ratio"]
TREND = ["ret_24h", "ret_7d", "range24_vs_7d"]
NEW = POSITION + FLOW + TREND


def walk_clf(P, feats, make_y, groups=None):
    """Monthly walk-forward. `groups` fits one model per regime bucket."""
    s = pd.Series(np.nan, index=P.index, dtype=float)
    for m in sorted(x for x in P.month.unique() if x >= FIRST_TEST):
        tr, te = P.month < m, P.month == m
        if tr.sum() < 500:
            continue
        for gval in ([None] if groups is None else sorted(P[groups].dropna().unique())):
            gtr = tr if gval is None else (tr & (P[groups] == gval))
            gte = te if gval is None else (te & (P[groups] == gval))
            if gtr.sum() < 250 or not gte.any():
                # too thin to fit its own model: fall back to the pooled fit
                gtr, gte = tr, gte
                if not gte.any():
                    continue
            use = [f for f in feats if P.loc[gtr, f].nunique(dropna=True) > 1]
            y = make_y(P.loc[gtr])
            if y.nunique() < 2:
                continue
            mdl = HistGradientBoostingClassifier(**GB).fit(P.loc[gtr, use], y)
            s[gte] = mdl.predict_proba(P.loc[gte, use])[:, 1]
    return s


def walk_size(P, feats):
    """The size model, for the agreement filter."""
    s = pd.Series(np.nan, index=P.index, dtype=float)
    for m in sorted(x for x in P.month.unique() if x >= FIRST_TEST):
        tr, te = P.month < m, P.month == m
        if tr.sum() < 500:
            continue
        use = [f for f in feats if P.loc[tr, f].nunique(dropna=True) > 1]
        mdl = HistGradientBoostingRegressor(**GB).fit(
            P.loc[tr, use], np.log1p(P.loc[tr, "peak"].clip(upper=1.0)))
        s[te] = mdl.predict(P.loc[te, use])
    return s


def show(name, res):
    for rate in RATES:
        r = res[rate]
        if not r:
            continue
        ci = f"[{r['lo']:.0%}, {r['hi']:.0%}]"
        lab = name if rate == RATES[0] else ""
        print(f"  {lab:<22}{rate:>6.1f}{r['n']:>6d}{r['precision']:>11.1%}{ci:>16}"
              f"{r['reached5']:>10.1%}{r['stopped']:>9.1%}{r['mean_peak']:>9.2%}")
    print()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--reps", type=int, default=4000)
    a = ap.parse_args()

    P = load("50x")
    base = [f for f in LIVE if f in P.columns]
    new = [f for f in NEW if f in P.columns]
    P["vband"] = pd.cut(P.qv, [0, 5e5, 1e6, 2e6, np.inf], labels=[0, 1, 2, 3])
    T = P[P.month >= FIRST_TEST].copy()
    days = T[T.month >= "2026-01"].date.nunique()
    print(f"\n  {len(T)} spikes, {days} days   base {len(base)} feats, "
          f"{len(new)} never tested   hit base rate {label_hit(T).mean():.1%}\n")

    # how much do the new columns even relate to the outcome, on their own?
    y = label_hit(T)
    print("  univariate AUC of each untested column (0.50 = nothing)")
    uni = {}
    for c in new:
        ok = T[c].notna()
        if ok.sum() < 100 or y[ok].nunique() < 2:
            continue
        auc = roc_auc_score(y[ok], T.loc[ok, c])
        uni[c] = max(auc, 1 - auc)
        print(f"    {c:<20}{uni[c]:>6.3f}{'  (inverted)' if auc < 0.5 else ''}")

    runs = {}
    runs["shipped 39 (hit)"] = walk_clf(P, base, label_hit)[T.index]
    runs["+ positioning"] = walk_clf(P, base + [c for c in POSITION if c in P.columns],
                                     label_hit)[T.index]
    runs["+ all 12 new"] = walk_clf(P, base + new, label_hit)[T.index]
    runs["per volume band"] = walk_clf(P, base + new, label_hit, groups="vband")[T.index]
    T = T.assign(**{f"P_{k}": v for k, v in runs.items()})
    T["size"] = walk_size(P, base)[T.index]

    # agreement: both models must rank it high, scored as the weaker of the two
    T["P_agree clf+size"] = np.minimum(T["P_shipped 39 (hit)"].rank(pct=True),
                                       T["size"].rank(pct=True))
    T["P_agree new+size"] = np.minimum(T["P_+ all 12 new"].rank(pct=True),
                                       T["size"].rank(pct=True))

    cols = [c for c in T.columns if c.startswith("P_")]
    print(f"\n  {'variant':<22}{'rate':>6}{'n':>6}{'precision':>11}{'wilson':>16}"
          f"{'reach+5%':>10}{'stopped':>9}{'mean pk':>9}")
    res = {}
    for c in cols:
        res[c[2:]] = curve(T, c, days)
        show(c[2:], res[c[2:]])

    print("  paired vs shipped 39 (hit), difference in precision")
    rng = np.random.default_rng(0)
    pair = {}
    for c in cols:
        if c == "P_shipped 39 (hit)":
            continue
        for rate in (3.0, 1.0):
            A, B = res[c[2:]][rate], res["shipped 39 (hit)"][rate]
            if not A or not B:
                continue
            da = rng.binomial(A["n"], A["precision"], a.reps)/A["n"]
            db = rng.binomial(B["n"], B["precision"], a.reps)/B["n"]
            d = da - db
            lo, hi = np.percentile(d, [2.5, 97.5])
            flag = "  <- better" if lo > 0 else ("  <- worse" if hi < 0 else "")
            pair[f"{c[2:]}@{rate}"] = {"diff": float(d.mean()),
                                       "lo": float(lo), "hi": float(hi)}
            print(f"    {c[2:]:<22} @{rate:>4.1f}/day  "
                  f"{A['precision'] - B['precision']:+.1%}  CI [{lo:+.1%}, {hi:+.1%}]{flag}")

    (OUT_DIR / "precision_v2.json").write_text(json.dumps(
        {"univariate": uni, "curves": res, "paired": pair}, indent=1, default=float))
    T[["symbol", "ts", "date", "month", "peak", "max_gain", "worst_pre"] + cols].to_parquet(
        OUT_DIR / "precision_v2.parquet", index=False)
    print(f"\n  wrote {OUT_DIR / 'precision_v2.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
