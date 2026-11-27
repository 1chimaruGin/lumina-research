#!/usr/bin/env python3
"""
Spot-vs-perp features: is the spike real demand, or only leverage?

    python spot_features.py

Everything measured until now came from the perpetual alone, which cannot
distinguish two very different events that look identical on a perp chart:

    somebody BOUGHT the asset          -> spot volume rises with the perp
    somebody LEVERED against the book  -> perp volume rises and spot does not

The second is what a squeeze looks like, and it is also what wash volume looks
like, since wash trading is cheapest on the venue with the lowest fees and the
least real inventory. The user's original instinct about manipulated volume is
exactly this distinction, and the perp-only view has been blind to it.

Features, all measured at or before the spike bar:

    spot_exists        does a Binance spot pair exist at all
    spot_qv_share      spot dollar volume / (spot + perp) in the spike bar
    spot_spike_ratio   spot's own volume-vs-baseline at the same minute
    spot_perp_gap      how much bigger the perp's spike is than spot's
    basis_bps          perp price vs spot price, in bps
    spot_lead_1h       spot volume in the hour BEFORE the spike vs its baseline

`spot_perp_gap` is the one carrying the hypothesis: large and positive means the
perp moved without the underlying, which is the manipulation signature.

Perp-only coins keep null features and a false `spot_exists`, rather than being
dropped — "this coin has no spot market" is itself information, and dropping
them would silently bias the sample toward larger, older listings.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sklearn.ensemble import HistGradientBoostingClassifier   # noqa: E402
from sklearn.metrics import roc_auc_score                     # noqa: E402

from vss import klines                                        # noqa: E402
from vss.config import DATA_DIR, OUT_DIR                      # noqa: E402

PUMP, DAYS = 0.50, 7
H = PUMP and DAYS * 1440

_S: dict[str, pd.DataFrame | None] = {}
_P: dict[str, pd.DataFrame] = {}


def spot(sym: str):
    if sym not in _S:
        if len(_S) >= 15:
            _S.pop(next(iter(_S)))
        try:
            d = klines.load("spot", sym)[["ts", "close", "quote_volume"]]
            _S[sym] = d if len(d) > 1440 else None
        except Exception:                                      # noqa: BLE001
            _S[sym] = None
    return _S[sym]


def perp(sym: str):
    if sym not in _P:
        if len(_P) >= 15:
            _P.pop(next(iter(_P)))
        _P[sym] = klines.load("um", sym)[
            ["ts", "open", "high", "close", "quote_volume"]]
    return _P[sym]


df = pd.read_parquet(DATA_DIR / "ml_dataset_depth_all.parquet")
df = df.sort_values("ts").reset_index(drop=True)
have = set(klines.stored_symbols("spot"))
print(f"{len(df):,} spike events | spot store has {len(have)} symbols", flush=True)

cols = {k: np.full(len(df), np.nan) for k in
        ("spot_qv_share", "spot_spike_ratio", "spot_perp_gap", "basis_bps",
         "spot_lead_1h")}
exists = np.zeros(len(df))
Y = np.full(len(df), np.nan)

for n, (sym, grp) in enumerate(df.groupby("symbol")):
    p = perp(sym)
    TSp = p["ts"].to_numpy(); Op = p["open"].to_numpy()
    HIp = p["high"].to_numpy(); CLp = p["close"].to_numpy()
    QVp = p["quote_volume"].to_numpy(dtype=float)
    s = spot(sym) if sym in have else None
    if s is not None:
        TSs = s["ts"].to_numpy(); CLs = s["close"].to_numpy()
        QVs = s["quote_volume"].to_numpy(dtype=float)
    for ix, ts0 in zip(grp.index, grp["ts"].to_numpy()):
        i = int(np.searchsorted(TSp, ts0))
        if i + 1 + DAYS * 1440 >= len(p) or i < 1500:
            continue
        en = Op[i + 1]
        if not np.isfinite(en) or en <= 0:
            continue
        Y[ix] = 1.0 if (HIp[i + 1:i + 1 + DAYS * 1440] >= en * (1 + PUMP)).any() else 0.0
        if s is None:
            continue
        j = int(np.searchsorted(TSs, ts0))
        if j < 1500 or j >= len(s):
            continue
        if abs(int(TSs[j]) - int(ts0)) > 60_000:      # spot bar must be the same minute
            continue
        exists[ix] = 1.0
        sq, pq = QVs[j], QVp[i]
        base_s = np.nanmean(QVs[j - 1440:j])
        base_p = np.nanmean(QVp[i - 1440:i])
        tot = sq + pq
        cols["spot_qv_share"][ix] = sq / tot if tot > 0 else np.nan
        rs = sq / base_s if base_s > 0 else np.nan
        rp = pq / base_p if base_p > 0 else np.nan
        cols["spot_spike_ratio"][ix] = rs
        cols["spot_perp_gap"][ix] = (np.log(rp / rs)
                                     if np.isfinite(rs) and np.isfinite(rp)
                                     and rs > 0 and rp > 0 else np.nan)
        if CLs[j] > 0:
            cols["basis_bps"][ix] = (CLp[i] / CLs[j] - 1.0) * 10_000
        prior = np.nansum(QVs[j - 60:j])
        cols["spot_lead_1h"][ix] = (prior / (base_s * 60)) if base_s > 0 else np.nan
    if (n + 1) % 60 == 0:
        print(f"  {n+1} symbols processed", flush=True)

for k, v in cols.items():
    df[k] = v
df["spot_exists"] = exists
df["Y"] = Y
df = df[np.isfinite(df["Y"])].reset_index(drop=True)
NEW = list(cols) + ["spot_exists"]
df[["symbol", "day", "ts", "Y"] + NEW].to_parquet(
    DATA_DIR / "spot_features.parquet", index=False)

cov = df["spot_exists"].mean() * 100
print(f"\n{len(df):,} events with outcome | spot matched on {cov:.1f}%")
print(f"base pump rate {df['Y'].mean()*100:.2f}%\n")

sub = df[df.spot_exists == 1]
print("UNIVARIATE (events WITH a spot pair)")
print(f"{'feature':<20}{'pumped':>12}{'not pumped':>12}{'t':>8}")
for c in list(cols):
    x, y = sub.loc[sub.Y == 1, c].dropna(), sub.loc[sub.Y == 0, c].dropna()
    if len(x) < 30 or len(y) < 30:
        continue
    se = np.sqrt(x.var(ddof=1) / len(x) + y.var(ddof=1) / len(y))
    t = (x.mean() - y.mean()) / se if se > 0 else np.nan
    print(f"{c:<20}{x.median():>12.4f}{y.median():>12.4f}{t:>8.2f}")

pe = df.groupby("spot_exists")["Y"].agg(["mean", "count"])
print(f"\nPUMP RATE BY WHETHER A SPOT MARKET EXISTS")
for k, r in pe.iterrows():
    print(f"  spot_exists={int(k)}  n={int(r['count']):>6}  "
          f"pumped {r['mean']*100:5.2f}%")

DROP = {"symbol", "day", "ts", "up_first", "pumped", "peak", "trough", "mult",
        "entry", "win", "q", "chain", "base", "excess_peak", "pumped_excess",
        "btc_fwd", "Y"}
BASE = [c for c in df.columns if c not in DROP and c not in NEW
        and pd.api.types.is_numeric_dtype(df[c])]
df["q"] = df["day"].dt.to_period("Q").astype(str)
quarters = sorted(df["q"].unique())


def wf(cols_):
    ps, ys = [], []
    for i, q in enumerate(quarters):
        if i < 2:
            continue
        tr, te = df[df["q"] < q], df[df["q"] == q]
        if len(tr) < 3000 or len(te) < 300:
            continue
        g = HistGradientBoostingClassifier(
            max_iter=250, learning_rate=0.06, max_leaf_nodes=31,
            min_samples_leaf=60, l2_regularization=1.0,
            early_stopping=True, validation_fraction=0.15, random_state=0)
        g.fit(tr[cols_].to_numpy(float), tr["Y"].to_numpy())
        ps.append(g.predict_proba(te[cols_].to_numpy(float))[:, 1])
        ys.append(te["Y"].to_numpy())
    y, p = np.concatenate(ys), np.concatenate(ps)
    k = max(int(len(p) * 0.01), 20)
    return roc_auc_score(y, p), y[np.argsort(p)[::-1][:k]].mean() * 100


b, bp = wf(BASE)
v, vp = wf(BASE + NEW)
print(f"\nWALK-FORWARD ({len(BASE)} baseline features)")
print(f"  baseline        AUC {b:.4f}   top-1% precision {bp:5.1f}%")
print(f"  + spot features AUC {v:.4f}   top-1% precision {vp:5.1f}%")
print(f"  delta           AUC {v-b:+.4f}   precision {vp-bp:+5.1f}pp")
print(f"\n-> {DATA_DIR / 'spot_features.parquet'}")
