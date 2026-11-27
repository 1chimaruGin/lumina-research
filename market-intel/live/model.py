"""
The live +5% model: trained on every month before the current one, cut-off set
from walk-forward results of earlier months only. Run at the start of each month.

    python -m live.model            # builds live/models/model_<YYYY-MM>.joblib

Training rows = prespike50.csv (history) + finished live rows (live/live.db),
with the market-count features recomputed one deterministic way so training and
live agree exactly (see live/test_featurize.py).
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import (HistGradientBoostingClassifier,
                              HistGradientBoostingRegressor)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from vss.config import OUT_DIR                                 # noqa: E402
from predict5 import FEATS                                     # noqa: E402

HERE = Path(__file__).resolve().parent
MODELS = HERE / "models"
MARKET = ["same_min", "same_5min"]
ALL_FEATS = FEATS + MARKET
AIM = 0.70
OOF_FROM = "2025-12"
# The size model: regresses log1p(peak) rather than "does it clear +5%". Its top
# is where the big movers are -- at the 0.99 cut, 40% of signals reached +25%
# against a 3.6% base rate. Thresholds are quantiles of EARLIER months' scores.
# FROZEN 2026-09-23 for the 60-day forward test. Chosen once from the full
# precision/recall curve (operating_point.py) and not to be revisited while the
# test runs: at this cut, target +20% gives ~1.13 calls/day, precision 30.3%
# [25,36] (5.4x base) and recall 23.4% -- and it also contains 33% of all +50%
# moves. The tighter 0.99 cut reaches 66.7% precision but sees only 6.5% of the
# pumps; that alternative is recorded in out/operating_point.json.
BIG_Q = 0.95                 # the monster watch
FLOW_BUDGET = 3              # the everyday tier: about this many picks a day
# v2 (2026-09-21): the target is winsorised at +100% before the log. The eight
# spikes above that dominated the squared error and the fit chased them; capping
# them raised the budget-3 mean peak +0.86%/day and the top-1% mean 23.4→27.9%
# (improve_models.py, confirmed across caps +100..+200 and in both halves).
# v3 (2026-09-23): the objective changed from "expected peak" to "chance of a
# SUPER pump". Quantile regression at the 90th percentile predicts the UPSIDE of
# the distribution rather than its middle, which is what that question asks.
# Measured at the causal top 1%: >=20% in 52.8% of calls vs v2's 50.9%, >=50% in
# 15.1% vs 11.3%, consistent in both halves (superpump_study.py). The cap is
# dropped because winsorising removes exactly the tail being ranked.
BIG_CAP = None
BIG_QUANTILE = 0.90
BIG_VERSION = "v3-q90"
PARAMS = dict(max_depth=3, max_iter=300, learning_rate=0.04, min_samples_leaf=40,
              l2_regularization=1.0, random_state=0)


def training_rows() -> pd.DataFrame:
    P = pd.read_csv(OUT_DIR / "prespike50.csv")
    db = HERE / "live.db"
    if db.exists():
        with sqlite3.connect(db) as c:
            try:
                L = pd.read_sql("select features, symbol, ts, max_gain from spikes "
                                "where final = 1 and backfill = 0", c)
                if len(L):
                    F = pd.DataFrame([json.loads(x) for x in L.features])
                    F["symbol"], F["ts"], F["max_gain"] = L.symbol, L.ts, L.max_gain
                    P = pd.concat([P, F], ignore_index=True)
            except Exception:                                   # noqa: BLE001
                pass
    P = P.drop_duplicates(["symbol", "ts"]).sort_values("ts").reset_index(drop=True)
    P["am"] = P.s_cl.abs()
    P["y"] = (P.max_gain >= 0.05).astype(float)
    P["month"] = pd.to_datetime(P.ts, unit="ms").dt.strftime("%Y-%m")
    tsv = P.ts.to_numpy()
    d0 = tsv//86_400_000*86_400_000
    P["sofar"] = (np.searchsorted(tsv, tsv, side="left")
                  - np.searchsorted(tsv, d0, side="left")).astype(float)
    P["same_min"] = P.ts.map(P.groupby("ts").size()).astype(float)
    P["same_5min"] = (np.searchsorted(tsv, tsv, side="right")
                      - np.searchsorted(tsv, tsv - 300_000, side="left")).astype(float)
    return P


def build(month: str) -> dict:
    P = training_rows()
    P = P[P.month < month]
    oof = pd.Series(np.nan, index=P.index)
    for m in sorted(P.month.unique()):
        if m < OOF_FROM:
            continue
        tr, te = P.month < m, P.month == m
        mdl = HistGradientBoostingClassifier(**PARAMS).fit(P.loc[tr, ALL_FEATS], P.y[tr])
        oof[te] = mdl.predict_proba(P.loc[te, ALL_FEATS])[:, 1]
    h = P[oof.notna()]
    s, y = oof[oof.notna()].to_numpy(), h.y.to_numpy()
    thr = None
    for th in np.sort(np.unique(s))[::-1]:
        k = s >= th
        if k.sum() >= 15 and y[k].mean() >= AIM:
            thr = float(th)
    k = s >= thr
    final = HistGradientBoostingClassifier(**PARAMS).fit(P[ALL_FEATS], P.y)
    MODELS.mkdir(exist_ok=True)
    info = {"month": month, "threshold": thr, "aim": AIM, "trained_rows": int(len(P)),
            "trained_through": P.month.max(), "oof_calls": int(k.sum()),
            "oof_hit": float(y[k].mean()), "features": ALL_FEATS}
    joblib.dump({"model": final, **info}, MODELS / f"model_{month}.joblib")
    (MODELS / f"model_{month}.json").write_text(json.dumps(info, indent=1))
    return info


def training_rows_7d() -> pd.DataFrame:
    """Training rows carrying the UNCENSORED target. `max_gain` is the 24h peak;
    pk7.parquet adds the 7-day peak from the same entry. Rows whose 7-day window
    has not closed are absent by construction, so nothing partial leaks in."""
    P = training_rows()
    f = OUT_DIR / "pk7.parquet"
    if not f.exists():
        raise SystemExit("run build_pk7.py first")
    O = pd.read_parquet(f)[["symbol", "ts", "pk7", "wpre7", "tp7"]]
    P = P.merge(O, on=["symbol", "ts"], how="inner")
    P["peak7"] = P.pk7.clip(lower=0.0)
    return P


def build_big7(month: str) -> dict:
    """The parallel 7-day size model. Same features, same quantile loss, same
    walk-forward; only the outcome window differs. Kept separate from build_big
    so the frozen 24h operating point is untouched while this runs beside it."""
    P = training_rows_7d()
    P = P[P.month < month]
    oof = pd.Series(np.nan, index=P.index)
    for m in sorted(P.month.unique()):
        if m < OOF_FROM:
            continue
        tr, te = P.month < m, P.month == m
        if tr.sum() < 500:
            continue
        mdl = HistGradientBoostingRegressor(
            loss="quantile", quantile=BIG_QUANTILE, **PARAMS).fit(
            P.loc[tr, ALL_FEATS], np.log1p(P.loc[tr, "peak7"]))
        oof[te] = mdl.predict(P.loc[te, ALL_FEATS])
    dist = np.sort(oof.dropna().to_numpy())
    final = HistGradientBoostingRegressor(
        loss="quantile", quantile=BIG_QUANTILE, **PARAMS).fit(
        P[ALL_FEATS], np.log1p(P.peak7))
    MODELS.mkdir(exist_ok=True)
    info = {"month": month, "version": "v1-7d-q90", "horizon_days": 7,
            "quantile": BIG_QUANTILE, "big_q": BIG_Q,
            "trained_rows": int(len(P)), "trained_through": P.month.max(),
            "oof_rows": int(len(dist)),
            "thr_big": float(np.quantile(dist, BIG_Q)) if len(dist) else None,
            "features": ALL_FEATS}
    joblib.dump({"model": final, "dist": dist, **info},
                MODELS / f"big7_{month}.joblib")
    (MODELS / f"big7_{month}.json").write_text(json.dumps(info, indent=1))
    return info


def build_big(month: str) -> dict:
    """Walk-forward size model for `month`, plus the two live cut-offs.

    The cut-offs are quantiles of the out-of-sample scores EARLIER months
    earned, never of the month being judged, so a live score can be turned into
    a percentile the moment a spike closes.
    """
    P = training_rows()
    P = P[P.month < month]
    P["peak"] = P.max_gain.clip(lower=0.0)
    if BIG_CAP is not None:
        P["peak"] = P.peak.clip(upper=BIG_CAP)
    oof = pd.Series(np.nan, index=P.index)
    for m in sorted(P.month.unique()):
        if m < OOF_FROM:
            continue
        tr, te = P.month < m, P.month == m
        if tr.sum() < 500:
            continue
        mdl = HistGradientBoostingRegressor(
            loss="quantile", quantile=BIG_QUANTILE, **PARAMS).fit(
            P.loc[tr, ALL_FEATS], np.log1p(P.loc[tr, "peak"]))
        oof[te] = mdl.predict(P.loc[te, ALL_FEATS])
    dist = np.sort(oof.dropna().to_numpy())
    h = P[oof.notna()]
    days = pd.to_datetime(h.ts, unit="ms").dt.date.nunique()
    per_day = len(h)/days if days else 0.0
    q_flow = max(0.0, 1.0 - FLOW_BUDGET/per_day) if per_day else 0.9
    final = HistGradientBoostingRegressor(
        loss="quantile", quantile=BIG_QUANTILE, **PARAMS).fit(
        P[ALL_FEATS], np.log1p(P.peak))
    # The point prediction is an expected value and is right on average, but the
    # outcome is bimodal -- most picks fizzle, some run -- so a single number is
    # wrong on almost every row. Quartile models give the page an honest range.
    qs = {q: HistGradientBoostingRegressor(loss="quantile", quantile=q, **PARAMS)
             .fit(P[ALL_FEATS], np.log1p(P.peak)) for q in (0.25, 0.75)}
    MODELS.mkdir(exist_ok=True)
    info = {"month": month, "version": BIG_VERSION, "cap": BIG_CAP,
            "quantile": BIG_QUANTILE,
            "trained_rows": int(len(P)),
            "trained_through": P.month.max(), "oof_rows": int(len(dist)),
            "per_day": float(per_day), "q_flow": float(q_flow), "big_q": BIG_Q,
            "thr_flow": float(np.quantile(dist, q_flow)) if len(dist) else None,
            "thr_big": float(np.quantile(dist, BIG_Q)) if len(dist) else None,
            "features": ALL_FEATS}
    joblib.dump({"model": final, "q25": qs[0.25], "q75": qs[0.75], "dist": dist, **info},
                MODELS / f"big_{month}.joblib")
    (MODELS / f"big_{month}.json").write_text(json.dumps(info, indent=1))
    return info


if __name__ == "__main__":
    month = sys.argv[1] if len(sys.argv) > 1 else pd.Timestamp.now(tz="UTC").strftime("%Y-%m")
    print(build(month))
