#!/usr/bin/env python3
"""
Higher score must mean bigger peak. Nothing else.

    python monotone_study.py

The objective here is not money and not TP/SL. It is that the score ORDERS the
outcome, and specifically that a top score is not a dud. Two numbers decide it:

  gradient   median peak by score decile -- does it climb all the way, and does
             it keep climbing inside the TOP decile, which is where every
             previous attempt has gone flat
  risk       P(peak < 5% | top score) -- the confident call that flops, which is
             the thing being complained about

Candidates aimed at exactly that failure. The top of a single model's score is
partly luck: whichever rows the fit happened to land high. Averaging many fits
shrinks that luck without changing the signal, which is why bagging is the first
thing tried here rather than another feature.

  v2            the shipped winsorised log-peak regressor, one fit
  bag-k         average of k fits over bootstrap resamples, ranks averaged
  seed-k        average of k fits differing only by seed
  quantile q75  fit the 75th percentile instead of the mean
  rank-avg      average the regressor's rank with the classifier's rank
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
from scipy.stats import spearmanr

from improve_models import wilson
from rank_harness import FIRST_TEST, GB, load
from rank_live import LIVE
from vss.config import OUT_DIR

warnings.filterwarnings("ignore")
CAP = 1.0


def walk(P, feats, kind, k=1, seed0=0):
    """Monthly walk-forward. k>1 averages k fits, by RANK so scales cannot
    let one fit dominate the average."""
    s = pd.Series(np.nan, index=P.index, dtype=float)
    for m in sorted(x for x in P.month.unique() if x >= FIRST_TEST):
        tr, te = P.month < m, P.month == m
        if tr.sum() < 500:
            continue
        use = [f for f in feats if P.loc[tr, f].nunique(dropna=True) > 1]
        X, Xte = P.loc[tr, use], P.loc[te, use]
        y = np.log1p(P.loc[tr, "peak"].clip(upper=CAP))
        acc = np.zeros(te.sum())
        for j in range(k):
            rs = seed0 + j
            if kind == "bag" and k > 1:
                rng = np.random.default_rng(rs)
                idx = rng.integers(0, len(X), len(X))
                Xf, yf = X.iloc[idx], y.iloc[idx]
            else:
                Xf, yf = X, y
            if kind == "quant":
                mdl = HistGradientBoostingRegressor(loss="quantile", quantile=0.75,
                                                    **dict(GB, random_state=rs))
            elif kind == "clf":
                mdl = HistGradientBoostingClassifier(**dict(GB, random_state=rs))
                mdl.fit(Xf, (P.loc[tr, "max_gain"] >= 0.05).astype(int)
                        if kind == "clf" else yf)
                acc += pd.Series(mdl.predict_proba(Xte)[:, 1]).rank(pct=True).to_numpy()
                continue
            else:
                mdl = HistGradientBoostingRegressor(**dict(GB, random_state=rs))
            mdl.fit(Xf, yf)
            acc += pd.Series(mdl.predict(Xte)).rank(pct=True).to_numpy()
        s[te] = acc/k
    return s


def report(T, col, name, out):
    D = T.dropna(subset=[col]).copy()
    D["dec"] = pd.qcut(D[col].rank(method="first"), 10, labels=False) + 1
    g = D.groupby("dec").agg(n=("peak", "size"), med=("peak", "median"),
                             mean=("peak", "mean"),
                             p5=("max_gain", lambda x: (x >= .05).mean()),
                             p25=("peak", lambda x: (x >= .25).mean()))
    rho = spearmanr(D[col], D.peak).statistic
    top = D[D.dec == 10]
    rho_top = spearmanr(top[col], top.peak).statistic
    # the complaint, quantified: a top call that does not reach +5%
    risks = {}
    for q, lab in ((0.99, "top 1%"), (0.95, "top 5%"), (0.90, "top 10%")):
        K = D[D[col] >= D[col].quantile(q)]
        fail = int((K.max_gain < 0.05).sum())
        lo, hi = wilson(fail, len(K))
        risks[lab] = {"n": int(len(K)), "fail": fail/len(K), "lo": lo, "hi": hi,
                      "med_peak": float(K.peak.median())}
    viol = int((g.med.diff().dropna() < 0).sum())
    print(f"\n  {name}")
    print(f"    decile medians: " + " ".join(f"{v:.1%}" for v in g.med) +
          f"   ({viol} step{'s' if viol != 1 else ''} down)")
    print(f"    spearman all {rho:+.3f}   inside top decile {rho_top:+.3f}")
    for lab, r in risks.items():
        print(f"    {lab:<8} n={r['n']:>4}  FAILS to reach +5%: {r['fail']:>5.1%} "
              f"[{r['lo']:.0%}, {r['hi']:.0%}]   median peak {r['med_peak']:>6.2%}")
    out[name] = {"rho": float(rho), "rho_top": float(rho_top),
                 "violations": viol, "risk": risks,
                 "deciles": [float(v) for v in g.med]}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bag", type=int, default=20)
    a = ap.parse_args()
    P = load("50x")
    feats = [f for f in LIVE if f in P.columns]
    T = P[P.month >= FIRST_TEST].copy()
    print(f"\n  {len(T)} spikes, {T.date.nunique()} days   "
          f"base P(peak>=5%) = {(T.max_gain >= .05).mean():.1%}   "
          f"median peak {T.peak.median():.2%}")

    out = {}
    T["v2"] = walk(P, feats, "reg", 1)[T.index]
    report(T, "v2", "v2 (shipped, one fit)", out)
    for k in (5, a.bag):
        T[f"bag{k}"] = walk(P, feats, "bag", k)[T.index]
        report(T, f"bag{k}", f"bagged x{k}", out)
    T["seed10"] = walk(P, feats, "reg", 10)[T.index]
    report(T, "seed10", "seed-averaged x10", out)
    T["q75"] = walk(P, feats, "quant", 1)[T.index]
    report(T, "q75", "quantile q75", out)
    T["clf"] = walk(P, feats, "clf", 1)[T.index]
    T["rankavg"] = (T["v2"].rank(pct=True) + T["clf"].rank(pct=True))/2
    report(T, "rankavg", "regressor + classifier rank average", out)

    (OUT_DIR / "monotone_study.json").write_text(json.dumps(out, indent=1, default=float))
    T[["symbol", "ts", "date", "month", "peak", "max_gain",
       "v2", f"bag{a.bag}", "seed10", "q75", "rankavg"]].to_parquet(
        OUT_DIR / "monotone_scores.parquet", index=False)
    print(f"\n  wrote {OUT_DIR / 'monotone_study.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
