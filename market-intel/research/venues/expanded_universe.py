#!/usr/bin/env python3
"""
Does the +30% model hold on 1,900 coins instead of 530?

    python expanded_universe.py

The model is accurate when confident — 56.9% at p>=0.40, a 40x lift — but fires
only ~2.5 times a month on 530 Binance perps. Six other venues supply 1,421 more
coins, skewed toward exactly the profile that pumps. If precision survives the
move off Binance, trade count scales with the universe and the arithmetic
changes.

One confound has to be controlled or the test means nothing: the new venues give
daily OHLCV only — no open interest, no retail positioning, no spot-pair flag.
So a straight comparison would confuse "precision fell because the coins are
different" with "precision fell because the model lost five features". Three
models are therefore fitted:

    A  Binance, FULL features            the published 56.9%
    B  Binance, OHLCV-only features      the honest control
    C  Binance + 6 venues, OHLCV-only    the question

B vs A prices the features. C vs B prices the universe. Only C vs B answers
whether this download was worth doing.

Market-regime features are recomputed on whichever universe each model sees,
since "how many coins pumped yesterday" means something different across 530
coins than across 1,900.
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

from sklearn.ensemble import RandomForestClassifier            # noqa: E402
from sklearn.impute import SimpleImputer                       # noqa: E402
from sklearn.pipeline import make_pipeline                     # noqa: E402

from vss.config import DATA_DIR, OUT_DIR                       # noqa: E402

THRESH = 0.30
OHLCV_FEATS = ["age_days", "rvol_30d", "rvol_ratio", "qv_ma20", "qv_prev",
               "ret_prior_1d", "ret_prior_7d", "ret_prior_30d",
               "gain_hi_p1", "gain_hi_p2", "pumped_p1", "pumped_7d", "dow"]
EXTRA_FEATS = ["oi_usd_p1", "global_acct_ratio_p1", "top_pos_ratio_p1",
               "taker_ratio_p1", "oi_chg_prev", "has_spot"]
MKT = ["mkt_npump_p1", "mkt_npump_p3", "mkt_npump_p7", "mkt_pctup_p1",
       "mkt_medret_p1"]


def wilson(k, n, z=1.96):
    if n == 0:
        return (np.nan, np.nan)
    p = k/n; d = 1+z*z/n; c = (p+z*z/(2*n))/d
    h = z*np.sqrt(p*(1-p)/n + z*z/(4*n*n))/d
    return (100*max(c-h, 0), 100*min(c+h, 1))


def add_features(P: pd.DataFrame) -> pd.DataFrame:
    """Per-coin features from daily bars, all strictly prior-day."""
    P = P.sort_values(["coin", "day"]).reset_index(drop=True)
    g = P.groupby("coin")
    P["gain_hi"] = np.where(P["open"] > 0, P["high"]/P["open"] - 1.0, np.nan)
    P["Y"] = (P["gain_hi"] >= THRESH).astype(float)
    c = P["close"]
    P["ret_prior_1d"] = g["close"].transform(lambda s: s.shift(1).pct_change())
    P["ret_prior_7d"] = g["close"].transform(lambda s: s.shift(1)/s.shift(8) - 1)
    P["ret_prior_30d"] = g["close"].transform(lambda s: s.shift(1)/s.shift(31) - 1)
    P["rvol_30d"] = g["close"].transform(
        lambda s: s.pct_change().shift(1).rolling(30, min_periods=8).std())
    P["rvol_ratio"] = P["rvol_30d"] / g["rvol_30d"].transform(
        lambda s: s.shift(1).rolling(60, min_periods=10).mean())
    P["qv_prev"] = g["qv"].transform(lambda s: s.shift(1))
    P["qv_ma20"] = g["qv"].transform(
        lambda s: s.shift(1).rolling(20, min_periods=5).mean())
    P["gain_hi_p1"] = g["gain_hi"].transform(lambda s: s.shift(1))
    P["gain_hi_p2"] = g["gain_hi"].transform(lambda s: s.shift(2))
    P["pumped_p1"] = g["Y"].transform(lambda s: s.shift(1))
    P["pumped_7d"] = g["Y"].transform(
        lambda s: s.shift(1).rolling(7, min_periods=1).sum())
    P["age_days"] = g.cumcount()
    P["dow"] = pd.to_datetime(P["day"]*86_400_000, unit="ms", utc=True).dt.dayofweek
    return P


def add_regime(P: pd.DataFrame) -> pd.DataFrame:
    mk = P.groupby("day").agg(n_pump=("Y", "sum"), n=("Y", "size"),
                              pct_up=("ret_prior_1d", lambda s: float((s > 0).mean())),
                              med_ret=("ret_prior_1d", "median"))
    mk["mkt_npump_p1"] = mk["n_pump"].shift(1)
    mk["mkt_npump_p3"] = mk["n_pump"].shift(1).rolling(3).mean()
    mk["mkt_npump_p7"] = mk["n_pump"].shift(1).rolling(7).mean()
    mk["mkt_pctup_p1"] = mk["pct_up"].shift(1)
    mk["mkt_medret_p1"] = mk["med_ret"].shift(1)
    return P.merge(mk[MKT].reset_index(), on="day", how="left")


def evaluate(P, feats, label):
    P = P.dropna(subset=["Y"]).copy()
    P["q"] = pd.to_datetime(P["day"]*86_400_000, unit="ms",
                            utc=True).dt.to_period("Q").astype(str)
    qs = sorted(P["q"].unique())
    parts = []
    for q in qs[2:]:
        tr, te = P[P["q"] < q], P[P["q"] == q].copy()
        if len(tr) < 8000 or len(te) < 1000:
            continue
        Xtr = np.nan_to_num(tr[feats].to_numpy(float), nan=np.nan,
                            posinf=np.nan, neginf=np.nan)
        Xte = np.nan_to_num(te[feats].to_numpy(float), nan=np.nan,
                            posinf=np.nan, neginf=np.nan)
        ps = np.zeros(len(te))
        for s in range(4):
            m = make_pipeline(SimpleImputer(strategy="median"),
                              RandomForestClassifier(
                                  n_estimators=200, min_samples_leaf=5,
                                  max_features="sqrt", n_jobs=4, random_state=s))
            m.fit(Xtr, tr["Y"].to_numpy())
            ps += m.predict_proba(Xte)[:, 1]
            del m; gc.collect()
        te["_p"] = ps / 4
        parts.append(te)
    S = pd.concat(parts).reset_index(drop=True)
    nd = S["day"].nunique()
    print(f"\n  {label}")
    print(f"    {len(S):,} coin-days | {S['coin'].nunique():,} coins | "
          f"{nd} days | base {S['Y'].mean()*100:.2f}%")
    print(f"    {'gate':<7}{'names':>7}{'days':>6}{'hit%':>8}{'95% CI':>15}"
          f"{'per 30d':>9}")
    out = []
    for thr in (0.20, 0.30, 0.40):
        K = S[S["_p"] >= thr]
        if len(K) < 10:
            continue
        lo, hi = wilson(int(K["Y"].sum()), len(K))
        per30 = len(K)/nd*30
        print(f"    {thr:<7.2f}{len(K):>7}{K['day'].nunique():>6}"
              f"{K['Y'].mean()*100:>7.1f}%{f'[{lo:.1f}, {hi:.1f}]':>15}"
              f"{per30:>9.1f}")
        out.append({"model": label, "gate": thr, "n": len(K),
                    "hit": K["Y"].mean()*100, "per30": per30})
    return S, out


# ── A/B: Binance ────────────────────────────────────────────────────────
B = pd.read_parquet(DATA_DIR / "daily_panel.parquet")
B = B.rename(columns={"symbol": "coin"})
B["qv"] = B["qv"]
for c in ("oi_usd", "global_acct_ratio", "top_pos_ratio", "taker_ratio"):
    if c in B.columns:
        B[f"{c}_p1"] = B.groupby("coin")[c].shift(1)
B = add_features(B)
B = add_regime(B)
print(f"Binance panel: {len(B):,} rows, {B['coin'].nunique()} coins")

rows = []
_, o = evaluate(B, OHLCV_FEATS + MKT + [c for c in EXTRA_FEATS if c in B],
                "A  Binance, FULL features"); rows += o
_, o = evaluate(B, OHLCV_FEATS + MKT, "B  Binance, OHLCV-only (control)"); rows += o

# ── C: expanded ─────────────────────────────────────────────────────────
Mlt = pd.read_parquet(DATA_DIR / "multi_daily_raw.parquet")
now_ms = pd.Timestamp.now(tz="UTC").value // 10**6
Mlt = Mlt[Mlt["ts"] <= now_ms + 86_400_000]
# one venue per coin: the one with the most history
best = (Mlt.groupby(["base", "venue"]).size().reset_index(name="n")
        .sort_values("n", ascending=False).drop_duplicates("base"))
Mlt = Mlt.merge(best[["base", "venue"]], on=["base", "venue"])
Mlt["coin"] = Mlt["base"] + "USDT"
binance_coins = set(B["coin"].unique())
Mlt = Mlt[~Mlt["coin"].isin(binance_coins)]
E = pd.concat([
    B[["coin", "day", "open", "high", "low", "close", "qv"]],
    Mlt[["coin", "day", "open", "high", "low", "close", "qv"]],
]).reset_index(drop=True)
E = add_features(E)
E = add_regime(E)
print(f"\nExpanded panel: {len(E):,} rows, {E['coin'].nunique():,} coins "
      f"(+{E['coin'].nunique()-B['coin'].nunique():,} vs Binance alone)")
S, o = evaluate(E, OHLCV_FEATS + MKT, "C  Binance + 6 venues, OHLCV-only"); rows += o
S.to_parquet(OUT_DIR / "expanded_scored.parquet", index=False)

R = pd.DataFrame(rows)
R.to_csv(OUT_DIR / "expanded_universe.csv", index=False)
print("\n" + "=" * 62)
print("VERDICT")
print("=" * 62)
for thr in (0.30, 0.40):
    t = R[R.gate == thr]
    if len(t) < 3:
        continue
    a = t[t.model.str.startswith("A")].iloc[0]
    b = t[t.model.str.startswith("B")].iloc[0]
    c = t[t.model.str.startswith("C")].iloc[0]
    print(f"  p>={thr:.2f}")
    print(f"    features cost (A->B): {a['hit']:.1f}% -> {b['hit']:.1f}% "
          f"({b['hit']-a['hit']:+.1f}pp)")
    print(f"    universe gain (B->C): {b['hit']:.1f}% -> {c['hit']:.1f}% "
          f"({c['hit']-b['hit']:+.1f}pp), "
          f"trades/30d {b['per30']:.1f} -> {c['per30']:.1f} "
          f"({c['per30']/max(b['per30'],.01):.1f}x)")
print(f"\n-> {OUT_DIR / 'expanded_universe.csv'}")
