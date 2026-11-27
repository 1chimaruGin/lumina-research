#!/usr/bin/env python3
"""
Order-book features: what was WAITING, not what traded.

    python book_features.py

Every feature this project has ever used is derived from executed trades. The
book is the first look at resting liquidity — and the mechanism the whole thesis
assumes is a book-level one. "A whale pushes a thin coin" is a claim about how
little offer sits above the mid, which no trade-derived series can measure.

Computed strictly from snapshots at or BEFORE the spike minute:

    bk_imb_1 / bk_imb_5   bid share of resting notional at +/-1% and +/-5%
    bk_ask_thin           ask notional within +1%, relative to the spike bar's
                          own dollar volume — how many spike-sized orders it
                          would take to clear the offer
    bk_slope_ask          how fast depth thickens from +1% to +5%; a steep book
                          is one that gaps
    bk_ask_pull_1h        offer at +1% now vs its average over the prior hour.
                          Below 1 means offers were WITHDRAWN before the spike,
                          which is what somebody clearing the way looks like
    bk_bid_build_1h       the same for the bid: was support being stacked
    bk_notional           total resting notional, an absolute liquidity scale

The pull/build pair carries the real hypothesis. Imbalance and thinness are
largely restatements of size, which the model already has; a book that CHANGED
shape in the hour before the print is not.

Snapshots are 30 seconds apart, so the hour before a spike is ~120 of them —
enough to average without reaching so far back that it describes a different
regime.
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

BOOK_DIR = DATA_DIR / "book"
PUMP, DAYS = 0.50, 7

have = {}
for p in BOOK_DIR.glob("*/*.parquet"):
    have.setdefault(p.parent.name, set()).add(p.stem)
print(f"book store: {len(have)} symbols, "
      f"{sum(len(v) for v in have.values()):,} symbol-days", flush=True)

df = pd.read_parquet(DATA_DIR / "ml_dataset_depth_all.parquet")
df["dt"] = pd.to_datetime(df["ts"], unit="ms", utc=True)
df["dstr"] = df["dt"].dt.strftime("%Y-%m-%d")
df = df[[s in have and d in have[s] for s, d in zip(df["symbol"], df["dstr"])]]
df = df.sort_values("ts").reset_index(drop=True)
print(f"{len(df):,} spike events covered by the book sample", flush=True)

FEATS = ["bk_imb_1", "bk_imb_5", "bk_ask_thin", "bk_slope_ask",
         "bk_ask_pull_1h", "bk_bid_build_1h", "bk_notional"]
cols = {k: np.full(len(df), np.nan) for k in FEATS}
Y = np.full(len(df), np.nan)

_kl: dict[str, pd.DataFrame] = {}


def kl(sym):
    if sym not in _kl:
        if len(_kl) >= 12:
            _kl.pop(next(iter(_kl)))
        _kl[sym] = klines.load("um", sym)[
            ["ts", "open", "high", "quote_volume"]]
    return _kl[sym]


for n, (sym, grp) in enumerate(df.groupby("symbol")):
    k = kl(sym)
    TS = k["ts"].to_numpy(); O = k["open"].to_numpy()
    HI = k["high"].to_numpy(); QV = k["quote_volume"].to_numpy(dtype=float)
    for dstr, g2 in grp.groupby("dstr"):
        try:
            b = pd.read_parquet(BOOK_DIR / sym / f"{dstr}.parquet")
        except Exception:                                      # noqa: BLE001
            continue
        if b.empty:
            continue
        piv = b.pivot_table(index="ts", columns="percentage",
                            values="notional", aggfunc="last").sort_index()
        bts = piv.index.to_numpy()
        need = [-5, -1, 1, 5]
        if any(c not in piv.columns for c in need):
            continue
        A1 = piv[1].to_numpy(); A5 = piv[5].to_numpy()
        B1 = piv[-1].to_numpy(); B5 = piv[-5].to_numpy()
        for ix, ts0 in zip(g2.index, g2["ts"].to_numpy()):
            i = int(np.searchsorted(TS, ts0))
            if i + 1 + DAYS * 1440 >= len(k) or i < 100:
                continue
            en = O[i + 1]
            if not np.isfinite(en) or en <= 0:
                continue
            Y[ix] = 1.0 if (HI[i+1:i+1+DAYS*1440] >= en * (1 + PUMP)).any() else 0.0
            j = int(np.searchsorted(bts, ts0, side="right")) - 1
            if j < 5:
                continue
            a1, a5, b1, b5 = A1[j], A5[j], B1[j], B5[j]
            if not all(np.isfinite(v) for v in (a1, a5, b1, b5)):
                continue
            t1 = a1 + b1
            cols["bk_imb_1"][ix] = b1 / t1 if t1 > 0 else np.nan
            t5 = a5 + b5
            cols["bk_imb_5"][ix] = b5 / t5 if t5 > 0 else np.nan
            sq = QV[i]
            cols["bk_ask_thin"][ix] = a1 / sq if sq > 0 else np.nan
            cols["bk_slope_ask"][ix] = (np.log(a5 / a1)
                                        if a1 > 0 and a5 > 0 else np.nan)
            cols["bk_notional"][ix] = a5 + b5
            lo = max(j - 120, 0)
            pa = np.nanmean(A1[lo:j]) if j > lo else np.nan
            pb = np.nanmean(B1[lo:j]) if j > lo else np.nan
            cols["bk_ask_pull_1h"][ix] = a1 / pa if pa and pa > 0 else np.nan
            cols["bk_bid_build_1h"][ix] = b1 / pb if pb and pb > 0 else np.nan
    if (n + 1) % 50 == 0:
        print(f"  {n+1} symbols", flush=True)

for k_, v in cols.items():
    df[k_] = v
df["Y"] = Y
df = df[np.isfinite(df["Y"])].reset_index(drop=True)
cov = df[FEATS].notna().all(axis=1).mean() * 100
print(f"\n{len(df):,} events with outcome | book features on {cov:.1f}%")
print(f"base pump rate {df['Y'].mean()*100:.2f}%\n")
df[["symbol", "day", "ts", "Y"] + FEATS].to_parquet(
    DATA_DIR / "book_features.parquet", index=False)

print("UNIVARIATE")
print(f"{'feature':<20}{'pumped':>13}{'not pumped':>13}{'t':>8}")
for c in FEATS:
    x, y = df.loc[df.Y == 1, c].dropna(), df.loc[df.Y == 0, c].dropna()
    if len(x) < 20 or len(y) < 20:
        continue
    se = np.sqrt(x.var(ddof=1) / len(x) + y.var(ddof=1) / len(y))
    print(f"{c:<20}{x.median():>13.4f}{y.median():>13.4f}"
          f"{(x.mean()-y.mean())/se if se > 0 else np.nan:>8.2f}")

DROP = {"symbol", "day", "ts", "up_first", "pumped", "peak", "trough", "mult",
        "entry", "win", "q", "chain", "base", "excess_peak", "pumped_excess",
        "btc_fwd", "Y", "dt", "dstr"}
BASE = [c for c in df.columns if c not in DROP and c not in FEATS
        and pd.api.types.is_numeric_dtype(df[c])]
df["q"] = df["day"].dt.to_period("Q").astype(str)
quarters = sorted(df["q"].unique())


def wf(cs):
    ps, ys = [], []
    for i, q in enumerate(quarters):
        if i < 1:
            continue
        tr, te = df[df["q"] < q], df[df["q"] == q]
        if len(tr) < 600 or len(te) < 200:
            continue
        g = HistGradientBoostingClassifier(
            max_iter=200, learning_rate=0.06, max_leaf_nodes=15,
            min_samples_leaf=30, l2_regularization=1.0,
            early_stopping=True, validation_fraction=0.15, random_state=0)
        g.fit(tr[cs].to_numpy(float), tr["Y"].to_numpy())
        ps.append(g.predict_proba(te[cs].to_numpy(float))[:, 1])
        ys.append(te["Y"].to_numpy())
    if not ys:
        return np.nan, np.nan
    y, p = np.concatenate(ys), np.concatenate(ps)
    kk = max(int(len(p) * 0.05), 15)
    return roc_auc_score(y, p), y[np.argsort(p)[::-1][:kk]].mean() * 100


b, bp = wf(BASE)
v, vp = wf(BASE + FEATS)
print(f"\nWALK-FORWARD ({len(BASE)} baseline features, "
      f"{len(df):,} events — small sample, pilot only)")
print(f"  baseline        AUC {b:.4f}   top-5% precision {bp:5.1f}%")
print(f"  + book features AUC {v:.4f}   top-5% precision {vp:5.1f}%")
print(f"  delta           AUC {v-b:+.4f}   precision {vp-bp:+5.1f}pp")
print(f"\n-> {DATA_DIR / 'book_features.parquet'}")
