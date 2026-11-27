#!/usr/bin/env python3
"""
How much is each trade-derived feature actually worth?

    python ablate_trade_feats.py

Four features are missing on the non-Binance venues because only Binance
klines carry `trades` and `taker_buy_quote`. Before changing the data pipeline
to recover them, this measures what they are worth -- by removing them from the
BINANCE model, where they exist, and watching what happens on walk-forward.

What each venue could recover, from a live probe of their kline endpoints:

  aster        full Binance 12-field format: trades (idx 8) AND taker buy
               quote (idx 10). All four features recoverable.
  hyperliquid  candleSnapshot carries `n` (trade count) only. Recovers
               trades_ratio and trade_usd_spike; NOT buy_share_spike.
  bybit        7 fields, turnover only. Nothing recoverable from klines.
  okx          9 fields, no trade count or taker split. Nothing recoverable.

So the question that decides the work is narrow: is buy_share_spike worth a
trade-stream aggregator for hyperliquid, and are the other two worth a schema
change at all?
"""

from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import json
import warnings

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.metrics import roc_auc_score

from improve_models import wilson
from rank_harness import FIRST_TEST, GB
from vss.config import OUT_DIR

warnings.filterwarnings("ignore")
TRADE_FEATS = ["buy_share_spike", "trades_ratio", "trade_usd_spike", "ret_30d"]


def load():
    P = pd.read_csv(OUT_DIR / "prespike50.csv")
    P["am"] = P.s_cl.abs()
    P["peak"] = P.max_gain.clip(lower=0.0)
    P["month"] = pd.to_datetime(P.ts, unit="ms").dt.strftime("%Y-%m")
    P["date"] = pd.to_datetime(P.ts, unit="ms").dt.strftime("%Y-%m-%d")
    return P.dropna(subset=["peak"])


def walk(P: pd.DataFrame, feats: list[str]) -> pd.Series:
    s = pd.Series(np.nan, index=P.index, dtype=float)
    for m in sorted(x for x in P.month.unique() if x >= FIRST_TEST):
        tr, te = P.month < m, P.month == m
        if tr.sum() < 400 or not te.any():
            continue
        use = [f for f in feats if P.loc[tr, f].nunique(dropna=True) > 1]
        s[te] = HistGradientBoostingRegressor(
            loss="quantile", quantile=0.90, **GB).fit(
            P.loc[tr, use], np.log1p(P.loc[tr, "peak"])).predict(P.loc[te, use])
    return s


def report(P, s, label, base_hit=None):
    D = P.loc[s.notna()].copy()
    D["s"] = s[s.notna()]
    k = max(int(round(len(D)*0.01)), 1)
    top = D.nlargest(k, "s")
    hit20 = float((top.peak >= 0.20).mean())
    lo, hi = wilson(int((top.peak >= 0.20).sum()), len(top))
    auc = roc_auc_score((D.peak >= 0.10).astype(int), D.s)
    d = "" if base_hit is None else f"{(hit20-base_hit)*100:+6.1f}pp"
    print(f"  {label:<34}{auc:>8.3f}{hit20:>11.1%}   [{lo:.0%},{hi:.0%}]{d:>10}")
    return hit20


def main() -> int:
    P = load()
    from rank_live import LIVE
    feats = [f for f in LIVE if f in P.columns]
    print(f"\nBinance walk-forward, {len(P)} spikes, {len(feats)} features")
    print(f"  {'variant':<34}{'AUC +10%':>8}{'top1% >=20%':>11}{'wilson':>12}{'vs full':>10}")
    full = report(P, walk(P, feats), "full model")
    for f in TRADE_FEATS:
        if f in feats:
            report(P, walk(P, [x for x in feats if x != f]), f"without {f}", full)
    # what hyperliquid can actually reach: it can never have buy_share_spike
    # from candles, so this is its ceiling even after a schema change
    hl = [x for x in feats if x != "buy_share_spike"]
    report(P, walk(P, hl), "without buy_share_spike only", full)
    none4 = [x for x in feats if x not in TRADE_FEATS]
    report(P, walk(P, none4), "without all four (today's HL)", full)
    only_bss = none4 + ["buy_share_spike"]
    report(P, walk(P, [x for x in feats if x in only_bss]), "the four minus 3 (+buy_share only)", full)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
