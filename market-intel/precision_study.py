#!/usr/bin/env python3
"""
Fewer false positives: what actually raises precision on the HIT rule?

    python precision_study.py

The live scorer is trained on `peak >= +5%`, but a call is judged by
`peak > +5% AND worst_pre >= -5%` -- it is never taught to avoid the stop, so
every call that gets stopped out is a false positive it was not trained to see.
That is the first thing tested here.

  base p5          y = peak >= 5%              (what ships today)
  hit target       y = peak > 5% AND worst_pre >= -5%   (the rule we grade on)
  two-stage        P(peak >= 5%) x P(worst_pre >= -5%), two models multiplied
  stop model       P(worst_pre >= -5%) alone -- how much is there to gain
  hit + weights    hit target, class-weighted toward precision

Precision is meaningless without saying at what volume, so every variant is
reported along its own threshold curve: at 3, 2, 1 and 0.5 calls a day, what
share of calls were hits, with a Wilson interval because the top of the curve
is thin.  Thresholds always come from PRIOR months only.
"""

from __future__ import annotations

import argparse
import json
import warnings

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier

from improve_models import wilson
from rank_harness import FIRST_TEST, GB, load
from rank_live import LIVE
from vss.config import OUT_DIR

warnings.filterwarnings("ignore")
RATES = (3.0, 2.0, 1.0, 0.5)          # calls per day to compare at


def label_hit(P):
    return ((P.max_gain > 0.05) & (P.worst_pre >= -0.05)).astype(int)


def label_up(P):
    return (P.max_gain >= 0.05).astype(int)


def label_safe(P):
    return (P.worst_pre >= -0.05).astype(int)


def walk(P, feats, make_y, weight=None):
    """Monthly walk-forward probability for every row from FIRST_TEST on."""
    s = pd.Series(np.nan, index=P.index, dtype=float)
    for m in sorted(x for x in P.month.unique() if x >= FIRST_TEST):
        tr, te = P.month < m, P.month == m
        if tr.sum() < 500:
            continue
        use = [f for f in feats if P.loc[tr, f].nunique(dropna=True) > 1]
        y = make_y(P.loc[tr])
        w = None
        if weight:
            # push the fit toward being right when it says yes
            w = np.where(y == 1, 1.0, weight)
        mdl = HistGradientBoostingClassifier(**GB).fit(P.loc[tr, use], y, sample_weight=w)
        s[te] = mdl.predict_proba(P.loc[te, use])[:, 1]
    return s


def curve(T, col, days):
    """Causal threshold set on prior months to hit a target call rate."""
    out = {}
    for rate in RATES:
        picks = []
        for m in sorted(T.month.unique()):
            pri = T[T.month < m]
            if len(pri) < 800:
                continue
            per_day = len(pri)/pri.date.nunique()
            q = max(0.0, 1.0 - rate/per_day)
            picks.append(T[(T.month == m) & (T[col] >= pri[col].quantile(q))])
        K = pd.concat(picks) if picks else T.iloc[:0]
        if not len(K):
            out[rate] = None
            continue
        hit = int(((K.max_gain > 0.05) & (K.worst_pre >= -0.05)).sum())
        lo, hi = wilson(hit, len(K))
        out[rate] = {"n": int(len(K)), "per_day": len(K)/days,
                     "precision": hit/len(K), "lo": lo, "hi": hi,
                     "stopped": float((K.worst_pre < -0.05).mean()),
                     "reached5": float((K.max_gain > 0.05).mean()),
                     "mean_peak": float(K.peak.mean())}
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--reps", type=int, default=4000)
    a = ap.parse_args()

    P = load("50x")
    feats = [f for f in LIVE if f in P.columns]
    T = P[P.month >= FIRST_TEST].copy()
    days = T[T.month >= "2026-01"].date.nunique()
    base_hit = float(label_hit(T).mean())
    print(f"\n  {len(T)} spikes, {days} days, {len(feats)} features")
    print(f"  base rate of a HIT (peak>+5% and never -5% first): {base_hit:.1%}")
    print(f"  of which: reach +5% {label_up(T).mean():.1%}, "
          f"never -5% first {label_safe(T).mean():.1%}\n")

    V = {
        "base p5 (shipped)": dict(make_y=label_up),
        "hit target":        dict(make_y=label_hit),
        "hit + weight 2x":   dict(make_y=label_hit, weight=2.0),
        "stop model only":   dict(make_y=label_safe),
    }
    for name, kw in V.items():
        T["P_" + name] = walk(P, feats, **kw)[T.index]
    # two-stage: both things must go right, so multiply the two probabilities
    T["P_two-stage"] = T["P_base p5 (shipped)"]*T["P_stop model only"]

    cols = [c for c in T.columns if c.startswith("P_")]   # not "s_": see above
    res = {}
    print(f"  {'variant':<20}{'rate':>6}{'n':>6}{'precision':>11}{'wilson':>16}"
          f"{'reach+5%':>10}{'stopped':>9}{'mean pk':>9}")
    for c in cols:
        res[c[2:]] = curve(T, c, days)
        for rate in RATES:
            r = res[c[2:]][rate]
            if not r:
                continue
            ci = f"[{r['lo']:.0%}, {r['hi']:.0%}]"
            lab = c[2:] if rate == RATES[0] else ""
            print(f"  {lab:<20}{rate:>6.1f}{r['n']:>6d}{r['precision']:>11.1%}{ci:>16}"
                  f"{r['reached5']:>10.1%}{r['stopped']:>9.1%}{r['mean_peak']:>9.2%}")
        print()

    print("  paired vs shipped at each rate (difference in precision, bootstrapped)")
    rng = np.random.default_rng(0)
    pair = {}
    for c in cols:
        if c == "P_base p5 (shipped)":
            continue
        for rate in (3.0, 1.0):
            A, B = res[c[2:]][rate], res["base p5 (shipped)"][rate]
            if not A or not B:
                continue
            # independent samples (different picks), so bootstrap each side
            na, nb = A["n"], B["n"]
            da = rng.binomial(na, A["precision"], a.reps)/na
            db = rng.binomial(nb, B["precision"], a.reps)/nb
            d = da - db
            lo, hi = np.percentile(d, [2.5, 97.5])
            flag = "  <- better" if lo > 0 else ("  <- worse" if hi < 0 else "")
            pair[f"{c[2:]}@{rate}"] = {"diff": float(d.mean()), "lo": float(lo), "hi": float(hi)}
            print(f"    {c[2:]:<20} @{rate:>4.1f}/day  "
                  f"{A['precision'] - B['precision']:+.1%}  "
                  f"CI [{lo:+.1%}, {hi:+.1%}]{flag}")

    (OUT_DIR / "precision_study.json").write_text(
        json.dumps({"base_hit": base_hit, "curves": res, "paired": pair},
                   indent=1, default=float))
    T[["symbol", "ts", "date", "month", "peak", "max_gain", "worst_pre"] + cols].to_parquet(
        OUT_DIR / "precision_scores.parquet", index=False)
    print(f"\n  wrote {OUT_DIR / 'precision_study.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
