#!/usr/bin/env python3
"""
Is the pooled model's objective the right one for hyperliquid?

    python research/venues/hl_target.py

The size model's objective was chosen on binance: quantile regression at the
90th percentile of log1p(peak), because that ranks the UPSIDE of the
distribution (model.py, v3-q90). But the two venues have different move
distributions -- hyperliquid's median peak is 4.08% against binance's 3.42%,
while its drawdowns are much shallower (-3.58% vs -4.23%) and it reaches +15%
far less often. An objective tuned to binance's tail may simply be aimed at a
tail hyperliquid does not have.

This sweeps the objective, nothing else: same features, same walk-forward, same
estimator family. Judged on EV at equal trades/day with a day-level bootstrap
against the pooled score, because EV is what we trade and AUC has already
disagreed with EV once on this venue.
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import json
import sqlite3
import warnings

import numpy as np
import pandas as pd
from sklearn.ensemble import (HistGradientBoostingClassifier,
                              HistGradientBoostingRegressor)
from sklearn.metrics import roc_auc_score

warnings.filterwarnings("ignore")
ROOT = _pl.Path(__file__).resolve().parents[2]
DAY = 86_400_000
PARAMS = dict(max_depth=3, max_iter=300, learning_rate=0.04, min_samples_leaf=40,
              l2_regularization=1.0, random_state=0)
MIN_TRAIN_DAYS = 12
TP, SL = 0.15, 0.15


def load() -> tuple[pd.DataFrame, list[str]]:
    c = sqlite3.connect(ROOT / "live" / "live.db")
    d = pd.read_sql("select symbol, ts, date, features, score_big, max_gain, "
                    "min_draw, end_ret from spikes where venue='hyperliquid' "
                    "and final=1 and max_gain is not null and features is not null", c)
    F = pd.DataFrame([json.loads(x) for x in d.features])
    d = pd.concat([d.drop(columns=["features"]).reset_index(drop=True),
                   F.reset_index(drop=True)], axis=1)
    d = d.loc[:, ~d.columns.duplicated()].sort_values("ts").reset_index(drop=True)
    d["day"] = d.ts // DAY
    d["win"] = (d.max_gain >= 0.10).astype(int)
    d["ev"] = np.where(d.min_draw <= -SL, -SL,
                       np.where(d.max_gain >= TP, TP, d.end_ret))
    meta = ("symbol", "ts", "date", "score_big", "max_gain", "min_draw",
            "end_ret", "day", "win", "ev")
    feats = [c for c in d.columns if c not in meta and d[c].notna().mean() >= 0.5]
    return d, feats


# objective name -> (estimator factory, target builder)
ARMS = {
    "q90 log-peak (shipped)": (lambda: HistGradientBoostingRegressor(
        loss="quantile", quantile=0.90, **PARAMS), lambda y: np.log1p(y.clip(lower=0))),
    "q75 log-peak": (lambda: HistGradientBoostingRegressor(
        loss="quantile", quantile=0.75, **PARAMS), lambda y: np.log1p(y.clip(lower=0))),
    "q95 log-peak": (lambda: HistGradientBoostingRegressor(
        loss="quantile", quantile=0.95, **PARAMS), lambda y: np.log1p(y.clip(lower=0))),
    "mean log-peak": (lambda: HistGradientBoostingRegressor(**PARAMS),
                      lambda y: np.log1p(y.clip(lower=0))),
    "clf hit +5%": (lambda: HistGradientBoostingClassifier(**PARAMS),
                    lambda y: (y >= 0.05).astype(int)),
    "clf hit +8%": (lambda: HistGradientBoostingClassifier(**PARAMS),
                    lambda y: (y >= 0.08).astype(int)),
    "clf hit +10%": (lambda: HistGradientBoostingClassifier(**PARAMS),
                     lambda y: (y >= 0.10).astype(int)),
    "clf hit +15%": (lambda: HistGradientBoostingClassifier(**PARAMS),
                     lambda y: (y >= 0.15).astype(int)),
}


def walk(d, feats, make, target) -> np.ndarray:
    out = np.full(len(d), np.nan)
    days = sorted(d.day.unique())
    for i, dd in enumerate(days):
        if i < MIN_TRAIN_DAYS:
            continue
        tr = d[d.day < dd]
        te = d.index[d.day == dd]
        if len(tr) < 200 or not len(te):
            continue
        y = target(tr.max_gain)
        if hasattr(y, "nunique") and y.nunique() < 2:
            continue
        m = make()
        m.fit(tr[feats], y)
        X = d.loc[te, feats]
        out[te] = (m.predict_proba(X)[:, 1] if hasattr(m, "predict_proba")
                   else m.predict(X))
    return out


def ev_at(g, col, per_day):
    k = int(per_day*g.day.nunique())
    if k < 20 or k > len(g):
        return (np.nan, np.nan)
    t = g.nlargest(k, col)
    return (t.ev.mean(), t.win.mean())


def main() -> int:
    d, feats = load()
    print(f"{len(d):,} finished hyperliquid spikes / {d.day.nunique()} days, "
          f"{len(feats)} usable features")
    print(f"base +10% {d.win.mean()*100:.1f}%   median peak {d.max_gain.median()*100:.2f}%   "
          f"reaches +15% {(d.max_gain>=0.15).mean()*100:.1f}%\n")

    for name, (make, target) in ARMS.items():
        d[name] = walk(d, feats, make, target)
    g = d[d.score_big.notna() & np.isfinite(d[list(ARMS)[0]])].copy()
    print(f"=== objective sweep, out of sample on {len(g):,} rows / "
          f"{g.day.nunique()} days ===")
    print(f"  {'objective':<24}{'AUC':>8}" + "".join(f"{f'EV@{n}/day':>12}" for n in (2, 4))
          + f"{'win@2':>8}")
    rows = [("pooled score_big", "score_big")] + [(n, n) for n in ARMS]
    for lbl, col in rows:
        if col not in g or not np.isfinite(g[col]).any():
            continue
        a = roc_auc_score(g.win, g[col])
        e2, w2 = ev_at(g, col, 2); e4, _ = ev_at(g, col, 4)
        print(f"  {lbl:<24}{a:>8.4f}{e2*100:>11.2f}%{e4*100:>11.2f}%{w2*100:>7.1f}%")

    print("\n=== best arm vs pooled: day-level bootstrap of EV diff ===")
    cand = max(ARMS, key=lambda n: (ev_at(g, n, 2)[0] if np.isfinite(g[n]).any() else -9))
    days = g.day.unique()
    rng = np.random.default_rng(0)
    for n_pd in (2, 4):
        out = []
        for _ in range(1500):
            pick = rng.choice(days, len(days), replace=True)
            s = pd.concat([g[g.day == x] for x in pick], ignore_index=True)
            k = int(n_pd*len(pick))
            if k < 20 or k > len(s):
                continue
            out.append(s.nlargest(k, cand).ev.mean() - s.nlargest(k, "score_big").ev.mean())
        if not out:
            continue
        o = np.array(out); lo, hi = np.percentile(o, [2.5, 97.5])
        v = ("BEATS pooled" if lo > 0 else "loses" if hi < 0 else "cannot tell apart")
        print(f"  {cand} @{n_pd}/day  {o.mean()*100:+6.2f}pp  "
              f"[{lo*100:+.2f}, {hi*100:+.2f}]  {v}")
    print("\n  Objectives were swept here, so the winner is a SELECTED statistic.")
    print("  Selected statistics deflate out of sample -- that is exactly how the")
    print("  +$102k headline and the aster 2.4x both fell over.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
