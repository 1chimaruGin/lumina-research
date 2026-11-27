#!/usr/bin/env python3
"""
Should each exchange get its own size model?

    python venue_model.py                  # all venues
    python venue_model.py --venue hyperliquid

The shipped size model is trained on a year of Binance spikes and then applied
to all five venues. On hyperliquid that is worse than it sounds: four of its
features are 100% NaN there -- three because hyperliquid klines carry no
trade-level data (`buy_share_spike`, `trade_usd_spike`, `trades_ratio`) and one
because the feature needs 30 days of bars and that store only begins 2026-09-14
(`ret_30d`). `buy_share_spike` is the model's SINGLE most important feature by
permutation importance, and the four together hold 27% of total positive
importance. So hyperliquid is scored by a model missing its best input, which
is why its raw scores sit a third lower than Binance's and why its rows almost
never reach the top band.

Three ways to fix that, and they cost very different amounts of data:

  shipped     what runs today: 41 features, 4 of them always missing here
  pooled-35   SAME pooled training data, but restricted to the features this
              venue actually has. Costs nothing -- no new data needed.
  venue-only  trained on this venue's rows alone. Learns venue-specific
              structure but has only a fortnight of them.

Walk-forward by day, expanding window, trained strictly on earlier rows. With
~1.4k rows over 17 days the differences have to be large to mean anything, so
every number is reported with a day-level bootstrap.
"""

from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import argparse
import json
import sqlite3
import warnings

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.metrics import roc_auc_score

from rank_harness import GB
from vss.config import OUT_DIR

warnings.filterwarnings("ignore")
DB = "live/live.db"
MIN_TRAIN = 400
DAY = 86_400_000


def live_rows() -> pd.DataFrame:
    with sqlite3.connect(f"file:{DB}?mode=ro", uri=True) as c:
        L = pd.read_sql("select venue, symbol, ts, date, max_gain, features from spikes "
                        "where final = 1 and features is not null "
                        "and max_gain is not null order by ts", c)
    F = pd.json_normalize(L.features.map(json.loads))
    D = pd.concat([L.drop(columns=["features"]), F], axis=1)
    D["peak"] = D.max_gain.clip(lower=0.0)
    return D


def hist_rows() -> pd.DataFrame:
    P = pd.read_csv(OUT_DIR / "prespike50.csv")
    P["venue"] = "binance_hist"
    P["peak"] = P.max_gain.clip(lower=0.0)
    P["date"] = pd.to_datetime(P.ts, unit="ms").dt.strftime("%Y-%m-%d")
    return P


def usable(D: pd.DataFrame, feats: list[str]) -> list[str]:
    """Features this slice can actually supply: present, not all-NaN, not constant."""
    out = []
    for f in feats:
        if f not in D.columns:
            continue
        col = D[f]
        if col.isna().mean() > 0.5 or col.nunique(dropna=True) < 2:
            continue
        out.append(f)
    return out


def fit(T: pd.DataFrame, feats: list[str], params: dict | None = None):
    """Trains on the features the TRAINING frame can actually supply, and
    returns that list so prediction uses the same columns. Needed because the
    historical CSV and the live feature JSON do not carry identical columns:
    reindexing to the union silently creates an all-NaN column, which on an
    early fold is the whole training set and the binner dies on it."""
    use = usable(T, feats)
    m = HistGradientBoostingRegressor(loss="quantile", quantile=0.90,
                                      **(params or GB)).fit(
        T.reindex(columns=use).astype(float), np.log1p(T.peak))
    return m, use


SMALL = dict(max_depth=2, max_iter=120, learning_rate=0.06,
             min_samples_leaf=60, l2_regularization=5.0, random_state=0)


def day_scores(venue: str, L: pd.DataFrame, H: pd.DataFrame,
               shipped, ship_feats: list[str]) -> pd.DataFrame:
    V = L[L.venue == venue].copy()
    if V.empty:
        return pd.DataFrame()
    f35 = usable(V, ship_feats)                       # what this venue supplies
    pool = pd.concat([H, L], ignore_index=True).sort_values("ts")
    out = []
    for d in sorted(V.date.unique()):
        te = V[V.date == d]
        t0 = te.ts.min()
        tr_v = V[V.ts < t0]
        tr_p = pool[pool.ts < t0]
        if len(tr_p) < MIN_TRAIN or te.empty:
            continue
        r = te[["venue", "symbol", "ts", "date", "peak"]].copy()
        # DIAGNOSTIC ONLY, NOT A FAIR ARM. big_2026-10 was trained through
        # September, and almost every row tested here is a September row, so
        # this arm is scoring its own training data. Kept visible so the size
        # of that advantage is on the record rather than mistaken for skill.
        r["shipped_LEAKY"] = shipped.predict(te.reindex(columns=ship_feats).astype(float))
        # the honest baseline: same pooled data and the SAME full feature set
        # (NaN routing intact, which is what keeps the always-missing columns
        # useful), but trained strictly on rows older than this test day.
        m, u = fit(tr_p, ship_feats)
        r["pooled_full"] = m.predict(te.reindex(columns=u).astype(float))
        m, u = fit(tr_p, f35)
        r["pooled35"] = m.predict(te.reindex(columns=u).astype(float))
        # the venue's own rows are far fewer, so it also gets a model sized for
        # them -- shallower, fewer rounds, bigger leaves. Judging a thin dataset
        # with parameters tuned on 9k rows would be a rigged comparison.
        # partial pooling: the whole pool, full feature set (so NaN routing is
        # kept intact), plus a venue indicator so the model can learn an offset
        # or different splits for this venue without being starved of data.
        trp = tr_p.copy(); tep = te.copy()
        vcol = sorted(pool.venue.unique())
        for v2 in vcol:
            trp[f"v_{v2}"] = (trp.venue == v2).astype(float)
            tep[f"v_{v2}"] = (tep.venue == v2).astype(float)
        vf = ship_feats + [f"v_{v2}" for v2 in vcol]
        m, u = fit(trp, vf)
        r["pooled_venue"] = m.predict(tep.reindex(columns=u).astype(float))
        if len(tr_v) >= MIN_TRAIN:
            m, u = fit(tr_v, f35)
            r["venueonly"] = m.predict(te.reindex(columns=u).astype(float))
            # capacity matched to a fortnight of rows rather than a year of them
            m, u = fit(tr_v, f35, SMALL)
            r["venuesmall"] = m.predict(te.reindex(columns=u).astype(float))
        out.append(r)
    return pd.concat(out) if out else pd.DataFrame()


def metrics(R: pd.DataFrame, col: str) -> dict:
    y10 = (R.peak >= 0.10).astype(int)
    k = max(int(round(len(R)*0.20)), 1)
    top = R.nlargest(k, col)
    return {"spearman": R[col].corr(R.peak, method="spearman"),
            "auc10": roc_auc_score(y10, R[col]) if y10.nunique() > 1 else np.nan,
            "top20_hit10": float((top.peak >= 0.10).mean()),
            "top20_med": float(top.peak.median())}


def boot(R: pd.DataFrame, a: str, b: str, n: int = 2000, seed: int = 0) -> tuple:
    """Day-level bootstrap on the gap in top-20% precision. Days, not rows:
    spikes cluster, so row resampling would understate the spread."""
    rng = np.random.default_rng(seed)
    days = R.date.unique()
    g = []
    for _ in range(n):
        S = pd.concat([R[R.date == d] for d in rng.choice(days, len(days), replace=True)])
        g.append(metrics(S, a)["top20_hit10"] - metrics(S, b)["top20_hit10"])
    return float(np.percentile(g, 2.5)), float(np.percentile(g, 97.5)), float(np.mean(np.array(g) > 0))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--venue", default=None)
    a = ap.parse_args()
    import joblib
    b = joblib.load("live/models/big_2026-10.joblib")
    shipped, ship_feats = b["model"], b["features"]
    L, H = live_rows(), hist_rows()
    venues = [a.venue] if a.venue else ["hyperliquid", "binance", "bybit", "okx", "aster"]
    allres = {}
    for v in venues:
        R = day_scores(v, L, H, shipped, ship_feats)
        if R.empty or len(R) < 50:
            print(f"\n{v}: only {len(R)} test rows after the expanding-window warm-up -- skipping")
            continue
        f35 = usable(L[L.venue == v], ship_feats)
        arms_all = [c for c in ("pooled_full", "pooled35", "pooled_venue", "venueonly", "venuesmall", "shipped_LEAKY")
                    if c in R.columns and R[c].notna().any()]
        # the venue-trained arms only exist once the venue has MIN_TRAIN rows of
        # its own, so every arm is judged on the rows ALL of them cover. Scoring
        # each on whatever it happens to have would compare different days.
        R = R.dropna(subset=arms_all)
        if len(R) < 50:
            print(f"\n{v}: {len(R)} rows common to all arms -- skipping")
            continue
        print(f"\n=== {v} ===  {len(R)} test rows over {R.date.nunique()} days "
              f"| {len(f35)}/{len(ship_feats)} features usable"
              f" | arms: {', '.join(arms_all)}")
        print(f"  {'arm':<12}{'spearman':>10}{'AUC +10%':>10}{'top20 +10%':>12}{'top20 med':>11}")
        arms = arms_all
        for col in arms:
            m = metrics(R, col)
            print(f"  {col:<12}{m['spearman']:>10.3f}{m['auc10']:>10.3f}"
                  f"{m['top20_hit10']:>11.1%}{m['top20_med']*100:>10.1f}%")
        base = (R.peak >= 0.10).mean()
        print(f"  {'(base rate)':<12}{'':>10}{'':>10}{base:>11.1%}")
        for arm in [c for c in arms if c != "pooled_full"]:
            lo, hi, pwin = boot(R, arm, "pooled_full")
            print(f"  {arm} vs pooled_full: top20 gap {metrics(R, arm)['top20_hit10']-metrics(R,'pooled_full')['top20_hit10']:+.1%}"
                  f"  95% CI [{lo:+.1%},{hi:+.1%}]  P(better)={pwin:.0%}")
        allres[v] = {c: metrics(R, c) for c in arms}
    (OUT_DIR / "venue_model.json").write_text(json.dumps(allres, indent=1, default=float))
    print(f"\nwrote {OUT_DIR/'venue_model.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
