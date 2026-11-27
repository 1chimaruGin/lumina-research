#!/usr/bin/env python3
"""
Rank by expected PAYOFF, not by probability of clearing a threshold.

    python rank_magnitude.py

Every model built here so far is a classifier: P(the day gains >= 30%). That
objective is wrong for a portfolio, and wrong in a specific, costly way. A coin
with a 90% chance of +31% outranks a coin with a 40% chance of +200%, even
though the second is worth more than twice as much. Optimising the threshold
optimises being RIGHT; we need to optimise being PAID.

Hence the diagnosis from the ceiling analysis: the best of our three picks gains
+29.2% at the median while the MEAN of the three is negative. The ranker is
sorting on the wrong quantity.

Four targets are compared on identical features, folds and model:

    CLS-30     P(gain >= 30%)              the current system
    CLS-15     P(gain >= 15%)              a lower bar, more positives to learn from
    MAG        log1p(open-to-high gain)    predict how FAR it travels
    PNL        the realised return of the actual exit rule

PNL is the honest objective: it prices a coin by what the strategy would have
earned holding it, so the ranker learns to avoid coins that spike and collapse as
well as coins that never move. Exit modelled from daily bars as: half out at
+30%, remainder to the close, stop at -50%.

Judged on the numbers that decide a portfolio — the MEAN return of the picks,
not the maximum, plus where the day's best coin lands in each ranking.
"""

from __future__ import annotations

import gc
import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
warnings.filterwarnings("ignore")

from sklearn.ensemble import (RandomForestClassifier,          # noqa: E402
                              RandomForestRegressor)
from sklearn.impute import SimpleImputer                       # noqa: E402
from sklearn.pipeline import make_pipeline                     # noqa: E402

from vss.config import DATA_DIR, OUT_DIR                       # noqa: E402

STOP, HALF = 0.50, 0.30
D = pd.read_parquet(DATA_DIR / "daily_panel.parquet").rename(
    columns={"symbol": "coin"})
D = D.sort_values(["coin", "day"]).reset_index(drop=True)
D = D[(D["open"] > 0) & D["high"].notna()].copy()
D["gain"] = D["high"]/D["open"] - 1.0
D["oc"] = D["close"]/D["open"] - 1.0
D["dn"] = D["low"]/D["open"] - 1.0
D = D[D["gain"].between(-0.5, 30)]

# realised P&L of the exit rule, from daily bars
D["pnl"] = np.where(
    D["dn"] <= -STOP, -STOP,
    np.where(D["gain"] >= HALF, 0.5*HALF + 0.5*D["oc"], D["oc"]))
D["y_cls30"] = (D["gain"] >= 0.30).astype(float)
D["y_cls15"] = (D["gain"] >= 0.15).astype(float)
D["y_mag"] = np.log1p(D["gain"].clip(-0.49, 10))
D["y_pnl"] = D["pnl"].clip(-0.6, 3.0)

g = D.groupby("coin")
for c in ("oi_usd", "global_acct_ratio", "top_pos_ratio", "taker_ratio"):
    if c in D.columns:
        D[f"{c}_p1"] = g[c].shift(1)
D["ret_prior_1d"] = g["close"].transform(lambda s: s.shift(1).pct_change())
D["ret_prior_7d"] = g["close"].transform(lambda s: s.shift(1)/s.shift(8)-1)
D["ret_prior_30d"] = g["close"].transform(lambda s: s.shift(1)/s.shift(31)-1)
D["rvol_30d"] = g["close"].transform(
    lambda s: s.pct_change().shift(1).rolling(30, min_periods=8).std())
D["rvol_ratio"] = D["rvol_30d"]/g["rvol_30d"].transform(
    lambda s: s.shift(1).rolling(60, min_periods=10).mean())
D["qv_prev"] = g["qv"].transform(lambda s: s.shift(1))
D["qv_ma20"] = g["qv"].transform(lambda s: s.shift(1).rolling(20, min_periods=5).mean())
D["gain_p1"] = g["gain"].transform(lambda s: s.shift(1))
D["gain_p2"] = g["gain"].transform(lambda s: s.shift(2))
D["pumped_7d"] = g["y_cls30"].transform(
    lambda s: s.shift(1).rolling(7, min_periods=1).sum())
D["age_days"] = g.cumcount()
D["dow"] = pd.to_datetime(D["day"]*86_400_000, unit="ms", utc=True).dt.dayofweek

mk = D.groupby("day").agg(np_=("y_cls30", "sum"), pu=("ret_prior_1d",
                          lambda s: float((s > 0).mean())))
mk["mkt_np1"] = mk["np_"].shift(1)
mk["mkt_np3"] = mk["np_"].shift(1).rolling(3).mean()
mk["mkt_pu1"] = mk["pu"].shift(1)
D = D.merge(mk[["mkt_np1", "mkt_np3", "mkt_pu1"]].reset_index(), on="day", how="left")

FE = ["age_days", "rvol_30d", "rvol_ratio", "qv_ma20", "qv_prev",
      "ret_prior_1d", "ret_prior_7d", "ret_prior_30d", "gain_p1", "gain_p2",
      "pumped_7d", "dow", "has_spot", "oi_chg_prev", "mkt_np1", "mkt_np3",
      "mkt_pu1", "oi_usd_p1", "global_acct_ratio_p1", "top_pos_ratio_p1",
      "taker_ratio_p1"]
FE = [c for c in FE if c in D.columns]
D["q"] = pd.to_datetime(D["day"]*86_400_000, unit="ms",
                        utc=True).dt.to_period("Q").astype(str)
qs = sorted(D["q"].unique())
print(f"{len(D):,} coin-days | {len(FE)} features | "
      f"{D['coin'].nunique()} coins")
print(f"base P(+30%) {D['y_cls30'].mean()*100:.2f}% | "
      f"mean realised pnl of a random coin {D['pnl'].mean()*100:+.2f}%\n",
      flush=True)

TARGETS = [("CLS-30", "y_cls30", "clf"), ("CLS-15", "y_cls15", "clf"),
           ("MAG", "y_mag", "reg"), ("PNL", "y_pnl", "reg")]
scored = {}
for lab, tgt, kind in TARGETS:
    parts = []
    for q in qs[2:]:
        tr, te = D[D["q"] < q], D[D["q"] == q].copy()
        if len(tr) < 8000 or len(te) < 1000:
            continue
        Xtr = np.nan_to_num(tr[FE].to_numpy(float), nan=np.nan,
                            posinf=np.nan, neginf=np.nan)
        Xte = np.nan_to_num(te[FE].to_numpy(float), nan=np.nan,
                            posinf=np.nan, neginf=np.nan)
        ps = np.zeros(len(te))
        for s in range(3):
            M = (RandomForestClassifier if kind == "clf" else RandomForestRegressor)(
                n_estimators=200, min_samples_leaf=5, max_features="sqrt",
                n_jobs=4, random_state=s)
            m = make_pipeline(SimpleImputer(strategy="median"), M)
            m.fit(Xtr, tr[tgt].to_numpy())
            ps += (m.predict_proba(Xte)[:, 1] if kind == "clf"
                   else m.predict(Xte))
            del m; gc.collect()
        te["_s"] = ps/3
        parts.append(te)
    scored[lab] = pd.concat(parts).reset_index(drop=True)
    print(f"  {lab} scored", flush=True)

print(f"\n{'='*70}")
print("RANKING QUALITY — what a portfolio of the picks actually earns")
print(f"{'='*70}")
print(f"{'target':<9}{'top1 pnl':>10}{'top3 MEAN':>11}{'top3 best':>11}"
      f"{'top5 MEAN':>11}{'best@rank':>11}{'x/30d top3':>12}")
res = []
for lab, _, _ in TARGETS:
    S = scored[lab]
    t1 = S.loc[S.groupby("day")["_s"].idxmax()]
    t3 = S.sort_values("_s", ascending=False).groupby("day").head(3)
    t5 = S.sort_values("_s", ascending=False).groupby("day").head(5)
    m3 = t3.groupby("day")["pnl"].mean()
    m5 = t5.groupby("day")["pnl"].mean()
    S2 = S.copy(); S2["rk"] = S2.groupby("day")["_s"].rank(ascending=False)
    bestrow = S2.loc[S2.groupby("day")["gain"].idxmax()]
    mult = (1 + m3.mean())**30 if m3.mean() > -1 else 0
    print(f"{lab:<9}{t1['pnl'].mean()*100:>9.2f}%{m3.mean()*100:>10.2f}%"
          f"{t3.groupby('day')['gain'].max().median()*100:>10.1f}%"
          f"{m5.mean()*100:>10.2f}%{bestrow['rk'].median():>11.0f}"
          f"{mult:>12.2f}x")
    res.append({"target": lab, "top1_pnl": t1["pnl"].mean()*100,
                "top3_mean": m3.mean()*100, "top5_mean": m5.mean()*100,
                "best_rank": bestrow["rk"].median(), "mult30": mult})
R = pd.DataFrame(res)
R.to_csv(OUT_DIR / "rank_magnitude.csv", index=False)
for lab, _, _ in TARGETS:
    scored[lab][["coin", "day", "_s", "pnl", "gain"]].to_parquet(
        OUT_DIR / f"rank_{lab}.parquet", index=False)
b = R.sort_values("top3_mean", ascending=False).iloc[0]
print(f"\nbest objective: {b['target']}  top-3 mean {b['top3_mean']:+.2f}%/day "
      f"-> {b['mult30']:.2f}x per 30 days")
cur = R[R.target == "CLS-30"].iloc[0]
print(f"vs current CLS-30: {cur['top3_mean']:+.2f}%/day ({cur['mult30']:.2f}x)")
print(f"-> {OUT_DIR / 'rank_magnitude.csv'}")
