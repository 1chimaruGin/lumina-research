#!/usr/bin/env python3
"""
§4.27c Binance whale vs crowd at t = 30 min after a spike, walk-forward by month.

    python research/features/whale_crowd_t30.py

Rows: §4.19 Binance spikes 2024-11 -> 2026-09 with aggTrades on disk for the first 30 min. Features from the
aggTrades in (ts, ts + 30 min]: notional share and net side of whale trades (>= $50k) and crowd trades (< $1k),
trade count, taker-buy share. Price-only features at t from the 1-min bars. Outcome: forward return from the
close at ts + 30 min to ts + 24 h. Model: small GBM, trained on months < M (>= 6 months), price-only vs price +
whale; out-of-fold Spearman; day-block bootstrap. Kill: RESEARCH.md §4.27a/c (and the combined model must
itself have positive skill).
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import json
import os

import numpy as np
import pandas as pd
from scipy.stats import spearmanr
from sklearn.ensemble import HistGradientBoostingRegressor

from live.common import MIN
from vss import klines
from vss.config import DATA_DIR, OUT_DIR

DAY, T30 = 86_400_000, 30*MIN
PRICE = ["ret_t", "max_t", "min_t", "vol_t"]
WHALE = ["n_agg", "taker_buy", "whale_share", "whale_net", "crowd_share", "crowd_net"]
PARAMS = dict(max_depth=3, max_iter=200, learning_rate=0.04, min_samples_leaf=40, l2_regularization=1.0, random_state=0)
AGG = DATA_DIR / "aggtrades" / "um"


def agg_window(sym: str, a: int, b: int) -> pd.DataFrame | None:
    days = sorted({pd.to_datetime(a, unit="ms").strftime("%Y-%m-%d"), pd.to_datetime(b, unit="ms").strftime("%Y-%m-%d")})
    parts = []
    for d in days:
        f = AGG / sym / f"{d}.parquet"
        if not f.exists():
            return None
        x = pd.read_parquet(f, columns=["transact_time", "is_buyer_maker", "usd"])
        parts.append(x[(x.transact_time > a) & (x.transact_time <= b)])
    return pd.concat(parts)


def build() -> pd.DataFrame:
    f = OUT_DIR / "whale_t30_rows.parquet"
    if f.exists():
        return pd.read_parquet(f)
    R = pd.read_parquet(OUT_DIR / "direction_rows.parquet", columns=["symbol", "ts", "month", "pct_m", "lres"])
    R = R[R.lres.notna() & (R.month >= "2024-11") & (R.month <= "2026-09")].reset_index(drop=True)
    have = set(os.listdir(AGG))
    R = R[R.symbol.isin(have)].reset_index(drop=True)
    out = []
    for sym, g in R.groupby("symbol"):
        d = klines.load("um", sym)
        t = d.ts.to_numpy(); h = d.high.to_numpy(float); l = d.low.to_numpy(float); c = d.close.to_numpy(float)
        for r in g.itertuples():
            i = int(np.searchsorted(t, r.ts)); k = int(np.searchsorted(t, r.ts + 29*MIN)); e = int(np.searchsorted(t, r.ts + DAY - MIN))
            if e >= len(t) or t[i] != r.ts or t[k] != r.ts + 29*MIN or t[e] != r.ts + DAY - MIN:
                continue
            x = agg_window(sym, r.ts, r.ts + T30)
            if x is None or len(x) < 50:
                continue
            buy = ~x.is_buyer_maker.to_numpy(); usd = x.usd.to_numpy(); tot = usd.sum()
            wh, cr = usd >= 50_000, usd < 1_000
            sgn = np.where(buy, 1.0, -1.0)
            ref = c[i]
            out.append({"symbol": sym, "ts": r.ts, "month": r.month, "pct_m": r.pct_m,
                        "ret_t": c[k]/ref - 1, "max_t": h[i+1:k+1].max()/ref - 1, "min_t": l[i+1:k+1].min()/ref - 1,
                        "vol_t": float(np.std(np.diff(np.log(c[i:k+1])))), "fwd": c[e]/c[k] - 1,
                        "n_agg": len(x), "taker_buy": usd[buy].sum()/tot,
                        "whale_share": usd[wh].sum()/tot, "whale_net": (sgn[wh]*usd[wh]).sum()/max(usd[wh].sum(), 1.0),
                        "crowd_share": usd[cr].sum()/tot, "crowd_net": (sgn[cr]*usd[cr]).sum()/max(usd[cr].sum(), 1.0)})
    D = pd.DataFrame(out).sort_values("ts").reset_index(drop=True)
    D.to_parquet(f, index=False)
    return D


def wf(D: pd.DataFrame, cols: list[str]) -> np.ndarray:
    p = np.full(len(D), np.nan); months = sorted(D.month.unique())
    for i, M in enumerate(months):
        if i < 6:
            continue
        m0 = int(pd.Timestamp(M + "-01", tz="UTC").timestamp()*1000)
        tr = (D.ts <= m0 - DAY).to_numpy(); te = (D.month == M).to_numpy()
        p[te] = HistGradientBoostingRegressor(**PARAMS).fit(D.loc[tr, cols].astype(float), D.fwd[tr]).predict(D.loc[te, cols].astype(float))
    return p


def main() -> int:
    D = build()
    print(f"{len(D):,} spikes with aggTrades in the first 30 min ({D.month.min()} -> {D.month.max()})", flush=True)
    p0, p1, pw = wf(D, PRICE), wf(D, PRICE + WHALE), wf(D, WHALE)
    m = ~np.isnan(p0); y = D.fwd.to_numpy()[m]; g = (D.ts.to_numpy() // DAY)[m]
    r = {k: spearmanr(p[m], y).correlation for k, p in (("price", p0), ("price+whale", p1), ("whale", pw))}
    rng = np.random.default_rng(0); days = np.unique(g); idx = {d: np.flatnonzero(g == d) for d in days}; diffs = []; comb = []
    for _ in range(2000):
        s = np.concatenate([idx[d] for d in rng.choice(days, len(days))])
        a = spearmanr(p1[m][s], y[s]).correlation; b = spearmanr(p0[m][s], y[s]).correlation
        diffs.append(a - b); comb.append(a)
    lo, hi = np.percentile(diffs, [2.5, 97.5]); clo = np.percentile(comb, 2.5)
    print(f"OOF rows {int(m.sum()):,}: Spearman price {r['price']:+.3f}   price+whale {r['price+whale']:+.3f}   whale-only {r['whale']:+.3f}")
    print(f"delta {r['price+whale'] - r['price']:+.3f} [{lo:+.3f}, {hi:+.3f}];  combined lower bound {clo:+.3f}")
    passed = bool(r["price+whale"] - r["price"] >= 0.03 and lo > 0 and clo > 0)
    print("VERDICT:", "PASS (gate)" if passed else "FAIL")
    for k in WHALE:
        q = pd.qcut(D[k].rank(method="first"), 5, labels=False)
        print(f"  {k:<12} fwd by quintile: " + " ".join(f"{D.fwd[q == i].mean()*100:+.2f}%" for i in range(5)))
    json.dump({"rows": int(m.sum()), **{f"rho_{k}": v for k, v in r.items()}, "delta_lo": lo, "delta_hi": hi, "pass": passed},
              open(OUT_DIR / "whale_t30.json", "w"), indent=1, default=float)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
