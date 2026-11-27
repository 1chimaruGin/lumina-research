#!/usr/bin/env python3
"""
Can the size model and the +5% scorer be improved without new features?

    python improve_models.py

The ablation said the feature set is the ceiling and the leak audit said
recency is worth 0.66% of top-3 peak.  So the candidates here are the things
that do not need new data: how the model is fit (depth, iterations, library),
what it is fit on (recency weighting, window length), what it is fit TO
(winsorised or robust targets), and blending.  Same 39 live features, same
monthly walk-forward, same causal rules as everything else -- so a number here
is comparable to the numbers in the model card.

Every variant is judged on the operating points that matter:
  budget 3/day   mean peak of the picks, share reaching +5%
  top 1%         the monster watch: share reaching +25%, with a Wilson interval
                 because n is ~50 and a point estimate would flatter
  paired         per-day difference vs the baseline on the budget-3 picks,
                 bootstrapped -- the test that decides
"""

from __future__ import annotations

import argparse
import json
import warnings

import numpy as np
import pandas as pd
from lightgbm import LGBMClassifier, LGBMRegressor
from sklearn.ensemble import (HistGradientBoostingClassifier,
                              HistGradientBoostingRegressor)
from sklearn.metrics import roc_auc_score

from rank_causal import causal_picks
from rank_harness import FIRST_TEST, GB, load
from rank_live import LIVE
from vss.config import OUT_DIR

warnings.filterwarnings("ignore")
DAY_MS = 86_400_000
LGB = dict(n_estimators=800, learning_rate=0.03, num_leaves=31, min_child_samples=30,
           subsample=0.8, subsample_freq=1, colsample_bytree=0.7, reg_lambda=1.0,
           random_state=0, verbose=-1)


# ----------------------------------------------------------------- fitting --
def weights(ts_train: np.ndarray, ts_now: int, half_life_days: float | None):
    if not half_life_days:
        return None
    age = (ts_now - ts_train)/DAY_MS
    return np.power(0.5, age/half_life_days)


def fit_reg(kind, X, y, w):
    if kind == "hgb":
        return HistGradientBoostingRegressor(**GB).fit(X, y, sample_weight=w)
    if kind == "hgb_deep":
        p = dict(GB, max_depth=5, min_samples_leaf=20)
        return HistGradientBoostingRegressor(**p).fit(X, y, sample_weight=w)
    if kind == "hgb_slow":
        p = dict(GB, max_iter=600, learning_rate=0.02)
        return HistGradientBoostingRegressor(**p).fit(X, y, sample_weight=w)
    if kind == "hgb_abs":
        p = dict(GB, loss="absolute_error")
        return HistGradientBoostingRegressor(**p).fit(X, y, sample_weight=w)
    if kind == "lgb":
        return LGBMRegressor(**LGB).fit(X, y, sample_weight=w)
    raise ValueError(kind)


def fit_clf(kind, X, y, w):
    if kind == "hgb":
        return HistGradientBoostingClassifier(**GB).fit(X, y, sample_weight=w)
    if kind == "hgb_deep":
        p = dict(GB, max_depth=5, min_samples_leaf=20)
        return HistGradientBoostingClassifier(**p).fit(X, y, sample_weight=w)
    if kind == "lgb":
        return LGBMClassifier(**LGB).fit(X, y, sample_weight=w)
    raise ValueError(kind)


def walk(P, feats, task, kind, half_life=None, window_days=None, cap=None):
    """Monthly walk-forward; every test row scored by a model that never saw
    its month.  Returns the out-of-sample score for every row from FIRST_TEST."""
    s = pd.Series(np.nan, index=P.index, dtype=float)
    for m in sorted(x for x in P.month.unique() if x >= FIRST_TEST):
        start = pd.Timestamp(m + "-01", tz="UTC").value // 10**6
        tr = P.month < m
        if window_days:
            tr &= P.ts >= start - window_days*DAY_MS
        te = P.month == m
        if tr.sum() < 500:
            continue
        use = [f for f in feats if P.loc[tr, f].nunique(dropna=True) > 1]
        X, Xte = P.loc[tr, use], P.loc[te, use]
        w = weights(P.loc[tr, "ts"].to_numpy(), start, half_life)
        if task == "reg":
            y = P.loc[tr, "peak"]
            if cap is not None:
                y = y.clip(upper=cap)
            mdl = fit_reg(kind, X, np.log1p(y), w)
            s[te] = mdl.predict(Xte)
        else:
            y = (P.loc[tr, "max_gain"] >= 0.05).astype(int)
            mdl = fit_clf(kind, X, y, w)
            s[te] = mdl.predict_proba(Xte)[:, 1]
    return s


# ------------------------------------------------------------------ scoring --
def wilson(k, n, z=1.96):
    if not n:
        return (np.nan, np.nan)
    p = k/n
    d = 1 + z*z/n
    c = (p + z*z/(2*n))/d
    h = z*np.sqrt(p*(1 - p)/n + z*z/(4*n*n))/d
    return (c - h, c + h)


def top_q(T, col, q=0.99):
    """Causal: threshold from prior months' OOS scores only."""
    keep = []
    for m in sorted(T.month.unique()):
        pri = T[T.month < m]
        if len(pri) < 800:
            continue
        keep.append(T[(T.month == m) & (T[col] >= pri[col].quantile(q))])
    return pd.concat(keep) if keep else T.iloc[:0]


def judge_reg(T, col, days):
    pk = causal_picks(T, col, 3)
    tq = top_q(T, col)
    k = int((tq.peak >= 0.25).sum())
    lo, hi = wilson(k, len(tq))
    return {"b3_per_day": len(pk)/days, "b3_mean": float(pk.peak.mean()),
            "b3_p5": float((pk.peak >= .05).mean()), "b3_p10": float((pk.peak >= .10).mean()),
            "top_n": int(len(tq)), "top_p25": k/len(tq) if len(tq) else np.nan,
            "top_p25_lo": lo, "top_p25_hi": hi,
            "top_mean": float(tq.peak.mean()) if len(tq) else np.nan,
            "spearman": float(T[col].corr(T.peak, method="spearman"))}


def judge_clf(T, col, days):
    pk = causal_picks(T, col, 3)
    hit = ((pk.max_gain > .05) & (pk.worst_pre >= -.05)).mean()
    return {"b3_per_day": len(pk)/days, "b3_mean": float(pk.peak.mean()),
            "b3_p5": float((pk.peak >= .05).mean()), "b3_hit": float(hit),
            "auc": float(roc_auc_score((T.max_gain >= .05).astype(int), T[col]))}


def paired_b3(T, a, b, reps=4000, seed=0):
    """Per-day mean peak of the budget-3 picks, a minus b, over shared days."""
    A, B = causal_picks(T, a, 3), causal_picks(T, b, 3)
    da, db = A.groupby("date").peak.mean(), B.groupby("date").peak.mean()
    com = da.index.intersection(db.index)
    D = (da[com] - db[com]).to_numpy()
    rng = np.random.default_rng(seed)
    bs = D[rng.integers(0, len(D), size=(reps, len(D)))].mean(axis=1)
    return {"diff": float(D.mean()), "lo": float(np.percentile(bs, 2.5)),
            "hi": float(np.percentile(bs, 97.5)), "days": int(len(D))}


def rank01(s: pd.Series) -> pd.Series:
    return s.rank(pct=True)


# --------------------------------------------------------------------- main --
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--reps", type=int, default=4000)
    a = ap.parse_args()

    P = load("50x")
    feats = [f for f in LIVE if f in P.columns]
    P["worst_pre"] = P.worst_pre.astype(float)
    T = P[P.month >= FIRST_TEST].copy()
    days = T[T.month >= "2026-01"].date.nunique()
    print(f"\n  {len(T)} spikes, {T.date.nunique()} days, {len(feats)} live features\n")

    # ---------------------------------------------------------- regressor --
    REG = {
        "base (shipped)":      dict(kind="hgb"),
        "deeper d5":           dict(kind="hgb_deep"),
        "slow 600@0.02":       dict(kind="hgb_slow"),
        "abs-error loss":      dict(kind="hgb_abs"),
        "recency hl90":        dict(kind="hgb", half_life=90),
        "recency hl45":        dict(kind="hgb", half_life=45),
        "window 180d":         dict(kind="hgb", window_days=180),
        "winsor +100%":        dict(kind="hgb", cap=1.0),
        "lightgbm":            dict(kind="lgb"),
        "lightgbm hl90":       dict(kind="lgb", half_life=90),
    }
    for name, kw in REG.items():
        T["r_" + name] = walk(P, feats, "reg", **kw)[T.index]
    # blends need the classifier too
    T["c_base"] = walk(P, feats, "clf", "hgb")[T.index]
    T["r_blend reg+clf"] = rank01(T["r_base (shipped)"]) + rank01(T["c_base"])
    T["r_blend hgb+lgb"] = rank01(T["r_base (shipped)"]) + rank01(T["r_lightgbm"])
    reg_cols = [c for c in T.columns if c.startswith("r_")]

    print("  SIZE MODEL — regressor variants")
    print(f"  {'variant':<18}{'b3/day':>7}{'b3 mean':>9}{'b3>=5%':>8}{'b3>=10%':>9}"
          f"{'top1% n':>9}{'>=25%':>8}{'wilson':>16}{'top mean':>10}{'rho':>7}")
    R = {}
    for c in reg_cols:
        r = judge_reg(T, c, days); R[c[2:]] = r
        ci = f"[{r['top_p25_lo']:.0%}, {r['top_p25_hi']:.0%}]"
        print(f"  {c[2:]:<18}{r['b3_per_day']:>7.2f}{r['b3_mean']:>9.2%}{r['b3_p5']:>8.1%}"
              f"{r['b3_p10']:>9.1%}{r['top_n']:>9d}{r['top_p25']:>8.1%}{ci:>16}"
              f"{r['top_mean']:>10.1%}{r['spearman']:>7.3f}")

    print("\n  paired vs base (shipped), per-day budget-3 mean peak")
    PR = {}
    for c in reg_cols:
        if c == "r_base (shipped)":
            continue
        v = paired_b3(T, c, "r_base (shipped)", a.reps); PR[c[2:]] = v
        flag = "  <- better" if v["lo"] > 0 else ("  <- worse" if v["hi"] < 0 else "")
        print(f"    {c[2:]:<18}{v['diff']:+7.2%}  CI [{v['lo']:+.2%}, {v['hi']:+.2%}]{flag}")

    # --------------------------------------------------------- classifier --
    CLF = {
        "base (shipped)": dict(kind="hgb"),
        "deeper d5":      dict(kind="hgb_deep"),
        "recency hl90":   dict(kind="hgb", half_life=90),
        "window 180d":    dict(kind="hgb", window_days=180),
        "lightgbm":       dict(kind="lgb"),
    }
    T["c_base (shipped)"] = T["c_base"]
    for name, kw in CLF.items():
        if name != "base (shipped)":
            T["c_" + name] = walk(P, feats, "clf", **kw)[T.index]
    clf_cols = [c for c in T.columns if c.startswith("c_") and c != "c_base"]
    print("\n  +5% SCORER — classifier variants")
    print(f"  {'variant':<18}{'b3/day':>7}{'b3 mean':>9}{'b3>=5%':>8}{'b3 hit':>8}{'AUC':>7}")
    C = {}
    for c in clf_cols:
        r = judge_clf(T, c, days); C[c[2:]] = r
        print(f"  {c[2:]:<18}{r['b3_per_day']:>7.2f}{r['b3_mean']:>9.2%}{r['b3_p5']:>8.1%}"
              f"{r['b3_hit']:>8.1%}{r['auc']:>7.3f}")
    print("\n  paired vs base (shipped), per-day budget-3 mean peak")
    PC = {}
    for c in clf_cols:
        if c == "c_base (shipped)":
            continue
        v = paired_b3(T, c, "c_base (shipped)", a.reps); PC[c[2:]] = v
        flag = "  <- better" if v["lo"] > 0 else ("  <- worse" if v["hi"] < 0 else "")
        print(f"    {c[2:]:<18}{v['diff']:+7.2%}  CI [{v['lo']:+.2%}, {v['hi']:+.2%}]{flag}")

    keep = ["symbol", "ts", "date", "month", "peak", "max_gain", "worst_pre"] + reg_cols + clf_cols
    T[keep].to_parquet(OUT_DIR / "improve_scores.parquet", index=False)
    (OUT_DIR / "improve_models.json").write_text(json.dumps(
        {"reg": R, "reg_paired": PR, "clf": C, "clf_paired": PC}, indent=1, default=float))
    print(f"\n  wrote {OUT_DIR / 'improve_models.json'} and improve_scores.parquet")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
