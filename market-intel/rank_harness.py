#!/usr/bin/env python3
"""
Within-day ranking harness.  The question is not "will this spike pump" but
"of today's spikes, which one pumps hardest" -- so every method here is scored
the same way: rank the day's candidates, take the top k, see what you got.

    python rank_harness.py                # 50x pool
    python rank_harness.py --pool 100x
    python rank_harness.py --perm 500     # slower, tighter p-values

Walk-forward: for test month M a model sees only rows strictly before M.
First test month is 2025-12, matching live/model.py, which leaves ~2.5 months
to learn from.  Baselines are scored on exactly the same test months so the
comparison is like for like.

Features are an ALLOW-LIST (model.py explains why -- a deny-list once let a
row-index column in).  `n_today` is excluded out of caution, though the audit
in rank_leak.py found it causal after all: features.py builds it as a running
cumcount over ts-sorted rows, so it is this symbol's spike ordinal SO FAR, not
the day's total.  Adding it back changes nothing -- 89% of rows are 1.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from lightgbm import LGBMRanker
from sklearn.ensemble import (HistGradientBoostingClassifier,
                              HistGradientBoostingRegressor)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from predict5 import FEATS                                    # noqa: E402
from vss.config import OUT_DIR                                # noqa: E402

POOLS = {"50x": "data/lake/prespike50.parquet",
         "100x": "data/lake/prespike.parquet"}
LEAKY = ["n_today"]                       # knows the rest of the day
CAUSAL = [f for f in FEATS if f not in LEAKY]
EXTRA = ["n_venues", "oi_to_vol24", "funding", "spot_share_24h",
         "btc_ret_1h", "btc_ret_24h", "vol24_vs_7d", "from_hi30"]
KS = (1, 3, 5, 10)
FIRST_TEST = "2025-12"
# graded relevance for LambdaRank: a +40% day must outrank a +6% day
CUTS = [0.05, 0.10, 0.25]
GB = dict(max_depth=3, max_iter=300, learning_rate=0.04,
          min_samples_leaf=40, l2_regularization=1.0, random_state=0)
RANKER = dict(n_estimators=300, learning_rate=0.05, num_leaves=15,
              min_child_samples=30, subsample=0.9, subsample_freq=1,
              colsample_bytree=0.8, random_state=0, verbose=-1)


def grade(y: pd.Series) -> np.ndarray:
    """0/1/2/3 buckets of the peak after entry."""
    return np.digitize(y.to_numpy(), CUTS)


def load(pool: str) -> pd.DataFrame:
    P = pd.read_parquet(POOLS[pool])
    P = P.drop_duplicates(["symbol", "ts"]).sort_values("ts").reset_index(drop=True)
    P["am"] = P.s_cl.abs()
    P["month"] = pd.to_datetime(P.date).dt.strftime("%Y-%m")
    P["peak"] = P.max_gain.clip(lower=0.0)
    P["g"] = grade(P.max_gain)
    return P


def day_metrics(T: pd.DataFrame, score: str) -> dict:
    """Rank each day by `score`, take the top k, report what the picks did."""
    out = {}
    for k in KS:
        cap, best, picks = [], [], []
        for _, d in T.groupby("date", sort=False):
            if len(d) < 2:
                continue
            top = d.nlargest(k, score, keep="first")
            ceiling = d.peak.max()
            cap.append(top.peak.max() / ceiling if ceiling > 0 else np.nan)
            best.append(bool(d.peak.idxmax() in top.index))
            picks.append(top)
        R = pd.concat(picks) if picks else T.iloc[:0]
        out[k] = {
            "days": len(cap),
            "capture": float(np.nanmean(cap)),          # share of the day's best peak
            "best_in_top": float(np.mean(best)),        # days whose winner we held
            "mean_peak": float(R.peak.mean()),
            "median_peak": float(R.peak.median()),
            "p5": float((R.max_gain >= 0.05).mean()),
            "p10": float((R.max_gain >= 0.10).mean()),
            "p25": float((R.max_gain >= 0.25).mean()),
            "n_picks": int(len(R)),
        }
    return out


def permutation(T: pd.DataFrame, score: str, reps: int, seed: int = 0) -> dict:
    """Shuffle scores *within each day*: does the ordering carry information?"""
    rng = np.random.default_rng(seed)
    real = {k: day_metrics(T, score)[k]["mean_peak"] for k in (1, 3)}
    S = T[["date", "peak", "max_gain"]].copy()
    hits = {k: 0 for k in real}
    draws = {k: [] for k in real}
    for _ in range(reps):
        S["sh"] = rng.random(len(S))
        m = day_metrics(S, "sh")
        for k in real:
            draws[k].append(m[k]["mean_peak"])
            hits[k] += m[k]["mean_peak"] >= real[k]
    return {k: {"real": real[k], "shuffled_mean": float(np.mean(draws[k])),
                "p": (hits[k] + 1) / (reps + 1)} for k in real}


def walk_forward(P: pd.DataFrame, feats: list[str], kind: str) -> pd.Series:
    """Out-of-sample score for every row from FIRST_TEST on; NaN before."""
    score = pd.Series(np.nan, index=P.index, dtype=float)
    months = sorted(m for m in P.month.unique() if m >= FIRST_TEST)
    for m in months:
        tr, te = P.month < m, P.month == m
        if tr.sum() < 500:
            continue
        # sklearn cannot bin a column that is constant or all-NaN in the fold
        # (funding, for one, only starts part-way through); LightGBM can.
        use = feats if kind == "rank" else \
            [f for f in feats if P.loc[tr, f].nunique(dropna=True) > 1]
        X, Xte = P.loc[tr, use], P.loc[te, use]
        if kind == "rank":
            A = P.loc[tr].sort_values("ts")
            mdl = LGBMRanker(objective="lambdarank", label_gain=[0, 1, 3, 7],
                             eval_at=[10], **RANKER)
            mdl.fit(A[use], A.g, group=A.groupby("date", sort=False).size().to_numpy())
            score[te] = mdl.predict(Xte)
        elif kind == "clf":
            mdl = HistGradientBoostingClassifier(**GB)
            mdl.fit(X, (P.loc[tr, "max_gain"] >= 0.05).astype(int))
            score[te] = mdl.predict_proba(Xte)[:, 1]
        elif kind == "reg":
            mdl = HistGradientBoostingRegressor(**GB)
            mdl.fit(X, np.log1p(P.loc[tr, "peak"]))
            score[te] = mdl.predict(Xte)
    return score


def paired(T: pd.DataFrame, a: str, b: str, k: int, reps: int = 5000,
           seed: int = 0) -> dict:
    """Beating random is easy.  This asks whether `a` beats `b` day for day:
    bootstrap the per-day difference in the top-k peak over days."""
    rows = []
    for _, d in T.groupby("date", sort=False):
        if len(d) < 2:
            continue
        rows.append((d.nlargest(k, a, keep="first").peak.mean(),
                     d.nlargest(k, b, keep="first").peak.mean()))
    D = np.array([x - y for x, y in rows])
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(D), size=(reps, len(D)))
    boot = D[idx].mean(axis=1)
    return {"days": len(D), "diff": float(D.mean()),
            "lo": float(np.percentile(boot, 2.5)),
            "hi": float(np.percentile(boot, 97.5)),
            "p_worse": float((boot <= 0).mean()),
            "win_days": float((D > 0).mean())}


def show(name: str, m: dict) -> None:
    for k in KS:
        r = m[k]
        print(f"  {name:<22} top{k:<3} capture {r['capture']:6.1%}  "
              f"winner held {r['best_in_top']:6.1%}  mean peak {r['mean_peak']:7.2%}  "
              f">5% {r['p5']:5.1%}  >10% {r['p10']:5.1%}  >25% {r['p25']:5.1%}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pool", default="50x", choices=list(POOLS))
    ap.add_argument("--perm", type=int, default=200)
    a = ap.parse_args()

    P = load(a.pool)
    feats = [f for f in CAUSAL if f in P.columns]
    feats += [f for f in EXTRA if f in P.columns and f not in feats]
    leak = [c for c in feats if c in
            ("max_gain", "min_draw", "worst_pre", "worst_post", "peak_min",
             "end_ret", "bars", "entry", "y_big", "y_first", "peak", "g")]
    assert not leak, f"outcome column in features: {leak}"

    for kind, col in (("rank", "s_rank"), ("clf", "s_clf"), ("reg", "s_reg")):
        P[col] = walk_forward(P, feats, kind)
    T = P[P.month >= FIRST_TEST].copy()
    T["rand"] = np.random.default_rng(0).random(len(T))
    assert T.s_rank.notna().all(), "ranker left test rows unscored"

    print(f"\npool {a.pool}   train {P.date.min()} -> {P.date.max()}   "
          f"test {T.date.min()} -> {T.date.max()}   "
          f"{len(T)} spikes over {T.date.nunique()} days   {len(feats)} features")
    print(f"  base rate: >5% {(T.max_gain >= .05).mean():.1%}   "
          f">10% {(T.max_gain >= .10).mean():.1%}   "
          f"mean peak {T.peak.mean():.2%}\n")

    res = {}
    for name, col in (("oracle (hindsight)", "peak"), ("random", "rand"),
                      ("1m reading r1", "r1"), ("dollar volume qv", "qv"),
                      ("|move| |s_cl|", "am"), ("spike range s_rng", "s_rng"),
                      ("classifier p(>5%)", "s_clf"), ("regressor log peak", "s_reg"),
                      ("RANKER lambdarank", "s_rank")):
        res[name] = day_metrics(T, col)
        show(name, res[name])
        print()

    perm = {}
    if a.perm:
        print("  permutation test (scores shuffled within each day, "
              f"{a.perm} reps)")
        for name, col in (("|move|", "am"), ("classifier", "s_clf"),
                          ("RANKER", "s_rank")):
            perm[name] = permutation(T, col, a.perm)
            for k, v in perm[name].items():
                print(f"    {name:<12} top{k}  real {v['real']:7.2%}  "
                      f"shuffled {v['shuffled_mean']:7.2%}  p = {v['p']:.3f}")

    print("\n  paired against |move|, the baseline to beat "
          "(per-day difference in mean top-k peak, bootstrapped)")
    pair = {}
    for name, col in (("classifier", "s_clf"), ("regressor", "s_reg"),
                      ("RANKER", "s_rank")):
        for k in (1, 3, 5):
            v = paired(T, col, "am", k)
            pair[f"{name}@{k}"] = v
            print(f"    {name:<11} top{k}  {v['diff']:+7.2%}  "
                  f"95% CI [{v['lo']:+.2%}, {v['hi']:+.2%}]  "
                  f"better on {v['win_days']:5.1%} of days"
                  f"{'   <- beats it' if v['lo'] > 0 else ''}")

    top1 = T.loc[T.groupby("date").s_rank.idxmax()]
    conc = top1.symbol.value_counts().head(5)
    print("\n  ranker top-1 concentration: " +
          ", ".join(f"{s} {n}" for s, n in conc.items()) +
          f"   (of {len(top1)} days, {top1.symbol.nunique()} distinct tokens)")

    path = OUT_DIR / f"rank_harness_{a.pool}.json"
    path.write_text(json.dumps({"pool": a.pool, "features": feats, "results": res,
                                "permutation": perm, "paired": pair}, indent=1))
    keep = ["symbol", "ts", "date", "month", "max_gain", "peak", "g", "am",
            "s_rng", "qv", "r1", "s_clf", "s_reg", "s_rank"]
    scores = OUT_DIR / f"rank_scores_{a.pool}.parquet"
    T[keep].to_parquet(scores, index=False)   # so comparisons need no retrain
    print(f"\n  wrote {path}\n  wrote {scores}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
