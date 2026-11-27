#!/usr/bin/env python3
"""
Predict the +30% SINGLE-DAY move, decided at the day's open.

    python pump30_model.py

Every earlier model here predicted "the price touches +50% at some point in the
next seven days". That is not the target. The target is a coin that moves +30%
or more IN A DAY, located before it happens, which is a different event with a
1.34% base rate instead of 4.65%.

Decision point is the day's OPEN, so every feature is built from days strictly
earlier. Three groups the panel study said matter:

    the coin      age, volatility, liquidity, prior drift, spot listing,
                  open interest and retail positioning — all lagged one day
    the wave      yesterday's pump count across the whole universe, and its
                  3-day average. Pumps cluster with autocorrelation +0.61, so
                  "is the tape hot" is a real input, not context
    the tape      BTC's move and volatility, market breadth, median open
                  interest change — all from yesterday

Anything computed from the target day itself is excluded by construction:
qv_ratio, mcap_proxy and drawdown-from-high all use same-day price or volume and
would leak the answer. That mistake has already been made twice in this project.

Scored by PRECISION at the top of the ranking — if the model names three coins,
how often does one of them actually move 30% that day — because that is what a
trade needs, not AUC.
"""

from __future__ import annotations

import argparse
import gc
import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
warnings.filterwarnings("ignore")

from sklearn.ensemble import RandomForestClassifier            # noqa: E402
from sklearn.impute import SimpleImputer                       # noqa: E402
from sklearn.pipeline import make_pipeline                     # noqa: E402

from vss.config import DATA_DIR, OUT_DIR                       # noqa: E402


def wilson(k, n, z=1.96):
    if n == 0:
        return (np.nan, np.nan)
    p = k/n; d = 1+z*z/n; c = (p+z*z/(2*n))/d
    h = z*np.sqrt(p*(1-p)/n + z*z/(4*n*n))/d
    return (100*max(c-h, 0), 100*min(c+h, 1))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--threshold", type=float, default=0.30)
    ap.add_argument("--top-k", type=int, default=3)
    a = ap.parse_args()

    D = pd.read_parquet(DATA_DIR / "daily_panel.parquet")
    M = pd.read_parquet(DATA_DIR / "market_daily.parquet")
    D = D.sort_values(["symbol", "day"]).reset_index(drop=True)

    # --- lag everything that is a same-day observation -------------------
    for c in ("oi_usd", "global_acct_ratio", "top_pos_ratio", "taker_ratio"):
        if c in D.columns:
            D[f"{c}_p1"] = D.groupby("symbol")[c].shift(1)
    D["qv_prev_ratio"] = (D["qv_prev"] /
                          D.groupby("symbol")["qv_ma20"].shift(0)).replace(
                              [np.inf, -np.inf], np.nan)
    D["gain_hi_p1"] = D.groupby("symbol")["gain_hi"].shift(1)
    D["gain_hi_p2"] = D.groupby("symbol")["gain_hi"].shift(2)
    D["pumped_p1"] = D.groupby("symbol")["is_pump"].shift(1)
    D["pumped_7d"] = (D.groupby("symbol")["is_pump"]
                      .transform(lambda s: s.shift(1).rolling(7, min_periods=1).sum()))
    D["rvol_ratio"] = D["rvol_30d"] / D.groupby("symbol")["rvol_30d"].transform(
        lambda s: s.shift(1).rolling(60, min_periods=10).mean())

    # --- market regime, all from yesterday -------------------------------
    Mk = M.sort_values("day").copy()
    Mk["mkt_npump_p1"] = Mk["n_pump"].shift(1)
    Mk["mkt_npump_p3"] = Mk["n_pump"].shift(1).rolling(3).mean()
    Mk["mkt_npump_p7"] = Mk["n_pump"].shift(1).rolling(7).mean()
    Mk["mkt_pctup_p1"] = Mk["pct_up"].shift(1)
    Mk["mkt_medret_p1"] = Mk["med_ret"].shift(1)
    Mk["mkt_gar_p1"] = Mk["med_gar"].shift(1)
    Mk["mkt_oi_p1"] = Mk["med_oi_chg"].shift(1)
    Mk["mkt_btc_p1"] = Mk["btc_ret"].shift(1)
    Mk["mkt_btcvol_p1"] = Mk["btc_rvol_30d"].shift(1)
    MK = [c for c in Mk.columns if c.startswith("mkt_")]
    D = D.merge(Mk[["day"] + MK], on="day", how="left")
    D["dow"] = pd.to_datetime(D["date"]).dt.dayofweek

    FEATS = ["age_days", "rvol_30d", "rvol_ratio", "qv_ma20", "qv_prev",
             "qv_prev_ratio", "ret_prior_1d", "ret_prior_7d", "ret_prior_30d",
             "oi_chg_prev", "has_spot", "gain_hi_p1", "gain_hi_p2",
             "pumped_p1", "pumped_7d", "dow",
             "oi_usd_p1", "global_acct_ratio_p1", "top_pos_ratio_p1",
             "taker_ratio_p1"] + MK
    FEATS = [c for c in FEATS if c in D.columns]
    D["Y"] = (D["gain_hi"] >= a.threshold).astype(float)
    D = D.dropna(subset=["Y", "gain_hi"])
    D["q"] = pd.to_datetime(D["date"]).dt.to_period("Q").astype(str)
    quarters = sorted(D["q"].unique())
    print(f"{len(D):,} coin-days | {len(FEATS)} features | "
          f"target >= +{a.threshold:.0%} in ONE day")
    print(f"base rate {D['Y'].mean()*100:.2f}%\n", flush=True)

    # leak guard
    for c in FEATS:
        v = D[c].to_numpy(float); y = D["Y"].to_numpy(float)
        m = np.isfinite(v) & np.isfinite(y)
        if m.sum() > 2000:
            r = abs(np.corrcoef(v[m], y[m])[0, 1])
            if np.isfinite(r) and r > 0.5:
                sys.exit(f"LEAK: {c} corr {r:.3f} with label")

    parts = []
    for q in quarters[2:]:
        tr, te = D[D["q"] < q], D[D["q"] == q].copy()
        if len(tr) < 8000 or len(te) < 1000:
            continue
        Xtr = np.nan_to_num(tr[FEATS].to_numpy(float), nan=np.nan,
                            posinf=np.nan, neginf=np.nan)
        Xte = np.nan_to_num(te[FEATS].to_numpy(float), nan=np.nan,
                            posinf=np.nan, neginf=np.nan)
        ytr = tr["Y"].to_numpy()
        ps = np.zeros(len(te))
        for s in range(4):
            m = make_pipeline(SimpleImputer(strategy="median"),
                              RandomForestClassifier(
                                  n_estimators=200, min_samples_leaf=5,
                                  max_features="sqrt", n_jobs=4, random_state=s))
            m.fit(Xtr, ytr)
            ps += m.predict_proba(Xte)[:, 1]
            del m
            gc.collect()
        te["_p"] = ps / 4
        parts.append(te)
        t = te.sort_values("_p", ascending=False).groupby("day").head(a.top_k)
        print(f"  {q}  {len(te):>7,} rows  base {te['Y'].mean()*100:4.2f}%  "
              f"top-{a.top_k} hit {t['Y'].mean()*100:5.1f}%", flush=True)

    S = pd.concat(parts).reset_index(drop=True)
    S.to_parquet(OUT_DIR / "pump30_scored.parquet", index=False)
    base = S["Y"].mean() * 100
    nd = S["day"].nunique()
    print(f"\n{'='*64}\nPREDICTING A +{a.threshold:.0%} DAY, decided at the open"
          f"\n{'='*64}")
    print(f"{len(S):,} coin-days | {nd} days | base {base:.2f}%\n")
    print("TOP-N PER DAY")
    for n in (1, 2, 3, 5, 10):
        p = S.sort_values("_p", ascending=False).groupby("day").head(n)
        lo, hi = wilson(int(p["Y"].sum()), len(p))
        anyday = p.groupby("day")["Y"].max().mean() * 100
        print(f"  top-{n:<3}{p['Y'].mean()*100:>7.1f}%  [{lo:.1f}, {hi:.1f}]"
              f"   lift {p['Y'].mean()*100/base:>4.1f}x   "
              f"at least one hits on {anyday:.0f}% of days")
    print("\nCONFIDENCE GATES")
    print(f"  {'p >=':<7}{'names':>7}{'days':>6}{'fires':>7}{'acc%':>8}{'95% CI':>15}")
    for thr in (0.05, 0.10, 0.15, 0.20, 0.30, 0.40):
        K = S[S["_p"] >= thr]
        if len(K) < 10:
            continue
        lo, hi = wilson(int(K["Y"].sum()), len(K))
        print(f"  {thr:<7.2f}{len(K):>7}{K['day'].nunique():>6}"
              f"{100*K['day'].nunique()/nd:>6.0f}%{K['Y'].mean()*100:>7.1f}%"
              f"{f'[{lo:.1f}, {hi:.1f}]':>15}")
    print(f"\n-> {OUT_DIR / 'pump30_scored.parquet'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
