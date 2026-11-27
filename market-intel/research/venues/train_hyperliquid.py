#!/usr/bin/env python3
"""
A hyperliquid-only score model, measured against the pooled one it would replace.

    python research/venues/train_hyperliquid.py

Why this is worth retesting after "per-venue models: do not". That verdict was
reached when hyperliquid had a fraction of today's history. It now carries 2,142
finished rows -- nearly 3x binance -- and three facts have since lined up:

  * hyperliquid is the only venue with positive measured EV (+0.68% at +15/-15,
    against binance -0.15% and okx -1.22%)
  * the pooled model is WEAKEST there: AUC 0.573 vs binance 0.646, top quintile
    1.6x vs 2.1x
  * 78% of its top picks are chronically-spiky coins, against 12% on binance,
    so the prior-spike-count effect (21.8% -> 5.6% monotone over 9,155 historical
    spikes, 12/12 months, corr 0.124 with n_big_14d) actually binds here

So we are running a binance-trained model on the one venue that pays, and it is
worst exactly there. That is the case for retesting; it is not a result.

Protocol. Daily expanding-window walk-forward: for each test day, train only on
strictly earlier days, predict that day, accumulate out-of-sample. That mirrors
production's monthly scheme at the only granularity 32 days permits. The pooled
model's stored score_big is read off the SAME rows, so the comparison is paired.
Judged on EV at equal trades/day with a day-level bootstrap, because days are
correlated and AUC is not what we trade.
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
DAY = 86_400_000
HERE = _pl.Path(__file__).resolve().parents[2]
PARAMS = dict(max_depth=3, max_iter=300, learning_rate=0.04, min_samples_leaf=40,
              l2_regularization=1.0, random_state=0)
MIN_TRAIN_DAYS = 14          # the walk-forward will not predict before this
TP, SL = 0.15, 0.15


def load() -> pd.DataFrame:
    c = sqlite3.connect(HERE / "live" / "live.db")
    d = pd.read_sql(
        "select symbol, ts, features, score_big, max_gain, min_draw, end_ret "
        "from spikes where venue='hyperliquid' and final=1 "
        "and max_gain is not null and features is not null", c)
    F = pd.DataFrame([json.loads(x) for x in d.features])
    d = pd.concat([d.drop(columns=["features"]), F], axis=1)
    d = d.loc[:, ~d.columns.duplicated()]
    d["day"] = d.ts // DAY
    d = d.sort_values("ts").reset_index(drop=True)
    # prior-30d spike count for this coin, from this table (the filter finding)
    seen: dict = {}
    for s, dd in zip(d.symbol, d.day):
        seen.setdefault(s, []).append(dd)
    d["n30"] = [sum(1 for x in seen[s] if 0 < dd - x <= 30)
                for s, dd in zip(d.symbol, d.day)]
    d["win"] = (d.max_gain >= 0.10).astype(int)
    # first-touch EV from stored extremes; a row that reached TP and also
    # breached SL is credited the LOSS (one-minute bars cannot order two
    # touches) -- the same conservative rule as bracket_eval
    d["ev"] = np.where(d.min_draw <= -SL, -SL,
                       np.where(d.max_gain >= TP, TP, d.end_ret))
    return d


def walk(d: pd.DataFrame, feats: list[str], kind: str) -> np.ndarray:
    """Out-of-sample prediction for every row a walk-forward can reach."""
    out = np.full(len(d), np.nan)
    days = sorted(d.day.unique())
    for i, dd in enumerate(days):
        if i < MIN_TRAIN_DAYS:
            continue
        tr = d[d.day < dd]
        te = d.index[d.day == dd]
        if len(tr) < 200 or not len(te):
            continue
        X = tr[feats]
        if kind == "reg":                       # production objective: v3-q90
            m = HistGradientBoostingRegressor(loss="quantile", quantile=0.90,
                                              **PARAMS)
            m.fit(X, np.log1p(tr.max_gain.clip(lower=0)))
            out[te] = m.predict(d.loc[te, feats])
        else:
            if tr.win.nunique() < 2:
                continue
            m = HistGradientBoostingClassifier(**PARAMS)
            m.fit(X, tr.win)
            out[te] = m.predict_proba(d.loc[te, feats])[:, 1]
    return out


def ev_at(g: pd.DataFrame, col: str, per_day: int) -> tuple[float, float]:
    k = int(per_day * g.day.nunique())
    if k < 20 or k > len(g):
        return (np.nan, np.nan)
    top = g.nlargest(k, col)
    return (top.ev.mean(), top.win.mean())


def boot(g: pd.DataFrame, a: str, b: str, per_day: int, n: int = 2000) -> tuple:
    """Day-level bootstrap of the EV difference (b - a). Days, not rows:
    spikes inside a day are correlated."""
    days = g.day.unique()
    rng = np.random.default_rng(0)
    out = []
    for _ in range(n):
        pick = rng.choice(days, len(days), replace=True)
        s = pd.concat([g[g.day == x] for x in pick], ignore_index=True)
        s["day"] = np.repeat(np.arange(len(pick)), [(g.day == x).sum() for x in pick])
        ea, _ = ev_at(s, a, per_day)
        eb, _ = ev_at(s, b, per_day)
        if np.isfinite(ea) and np.isfinite(eb):
            out.append(eb - ea)
    if not out:
        return (np.nan, np.nan, np.nan)
    o = np.array(out)
    return (o.mean(), np.percentile(o, 2.5), np.percentile(o, 97.5))


def main() -> int:
    d = load()
    drop = ("symbol", "ts", "score_big", "max_gain", "min_draw", "end_ret",
            "day", "n30", "win", "ev")
    # Three order-flow features (trade_usd_spike, trades_ratio, buy_share_spike)
    # are binance-only and arrive 0% populated here; ret_30d arrives 2%. The
    # pooled model is scored on them anyway, which is the likeliest reason it is
    # weakest on this venue. A venue-native model must not inherit that -- an
    # all-NaN column also breaks the binner outright.
    base, dead = [], []
    for c in d.columns:
        if c in drop:
            continue
        (base if d[c].notna().mean() >= 0.5 else dead).append(c)
    print(f"{len(d):,} finished hyperliquid spikes over {d.day.nunique()} days")
    print(f"base rate (+10%): {d.win.mean()*100:.1f}%   "
          f"mean EV at +{int(TP*100)}/-{int(SL*100)}: {d.ev.mean()*100:+.2f}%")
    print(f"{len(base)} usable features; dropped {len(dead)} too sparse to fit: "
          f"{', '.join(f'{c} {d[c].notna().mean()*100:.0f}%' for c in dead)}\n")

    arms = {"hl_reg": (base, "reg"),
            "hl_reg_n30": (base + ["n30"], "reg"),
            "hl_clf": (base, "clf")}
    for name, (fs, kind) in arms.items():
        d[name] = walk(d, fs, kind)
        print(f"  trained {name}: {int(np.isfinite(d[name]).sum())} out-of-sample rows")

    g = d[np.isfinite(d.hl_reg) & d.score_big.notna()].copy()
    print(f"\n=== paired comparison on {len(g):,} rows / {g.day.nunique()} days ===")
    print(f"  {'model':<14}{'AUC':>8}{'  |':<3}"
          + "".join(f"{f'EV@{n}/day':>12}" for n in (1, 2, 4)))
    for col in ("score_big", "hl_reg", "hl_reg_n30", "hl_clf"):
        if col not in g or not np.isfinite(g[col]).any():
            continue
        a = roc_auc_score(g.win, g[col])
        cells = "".join(f"{ev_at(g, col, n)[0]*100:>11.2f}%" for n in (1, 2, 4))
        tag = "  <- pooled (current)" if col == "score_big" else ""
        print(f"  {col:<14}{a:>8.4f}{'  |':<3}{cells}{tag}")

    print(f"\n=== win rate at equal trades/day ===")
    print(f"  {'model':<14}" + "".join(f"{f'{n}/day':>10}" for n in (1, 2, 4)))
    for col in ("score_big", "hl_reg", "hl_reg_n30", "hl_clf"):
        if col not in g or not np.isfinite(g[col]).any():
            continue
        print(f"  {col:<14}" + "".join(f"{ev_at(g, col, n)[1]*100:>9.1f}%"
                                       for n in (1, 2, 4)))

    print(f"\n=== does it BEAT pooled? day-level bootstrap of EV difference ===")
    for col in ("hl_reg", "hl_reg_n30", "hl_clf"):
        if col not in g or not np.isfinite(g[col]).any():
            continue
        for n in (2, 4):
            m, lo, hi = boot(g, "score_big", col, n)
            verdict = ("BEATS pooled" if lo > 0 else
                       "loses to pooled" if hi < 0 else "cannot tell apart")
            print(f"  {col:<12} @{n}/day  {m*100:+6.2f}pp  "
                  f"[{lo*100:+.2f}, {hi*100:+.2f}]  {verdict}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
