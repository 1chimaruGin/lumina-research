#!/usr/bin/env python3
"""
Liquidation features for the spike scorer.

    python research/features/liq_features.py

The only live finding with a directional signal that has never been in a
model: 45% of live spikes carry a forced liquidation in the same minute, and
those reach +10% at 20.4% against 15.8%. It has never been tested as a feature
for a structural reason, not a result -- liquidations are collected live only,
so the historical backtest is blind to them and every prior feature test ran
without them.

Side semantics are verified from data rather than docs. On 59,908 liquidation
minutes, SELL-only minutes move -0.106% and BUY-only +0.111%, so SELL is a LONG
being force-closed (forced selling) and BUY is a short being squeezed. Getting
that backwards would invert every feature here.

CAUSALITY. A liquidation prints the moment it fills, so liquidations inside the
spike minute are known by the end of that minute, and entry is the bar after.
They are therefore legitimately usable. Nothing from after the spike minute is
read.
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import glob
import sqlite3
import warnings

import numpy as np
import pandas as pd

from vss.config import OUT_DIR

warnings.filterwarnings("ignore")
MIN = 60_000
COLS = ["liq_usd", "liq_share", "liq_n", "liq_sellshare", "liq_max",
        "liq_pre60", "liq_pre60_share", "liq_burst"]


def load_liq() -> pd.DataFrame:
    fs = glob.glob("data/live_research/liquidations/**/*.parquet", recursive=True)
    out = []
    for p in fs:
        try:
            d = pd.read_parquet(p)
        except Exception:                                       # noqa: BLE001
            continue
        if d.empty or "ts" not in d:
            continue
        out.append(d)
    d = pd.concat(out, ignore_index=True)
    d["side_n"] = d.side.astype(str).str.upper()
    d = d[d.side_n.isin(["BUY", "SELL"])].copy()
    d["usd"] = d.price.astype(float)*d.qty.astype(float)
    d["m"] = (d.ts//MIN)*MIN
    # one row per symbol-minute-side keeps the later joins cheap
    g = d.groupby(["symbol", "m", "side_n"]).agg(usd=("usd", "sum"),
                                                 n=("usd", "size"),
                                                 mx=("usd", "max")).reset_index()
    return g


def build(spikes: pd.DataFrame, liq: pd.DataFrame) -> pd.DataFrame:
    """spikes needs symbol, ts, qv. Returns the same index plus COLS."""
    piv = liq.pivot_table(index=["symbol", "m"], columns="side_n",
                          values=["usd", "n", "mx"], fill_value=0.0)
    piv.columns = [f"{a}_{b}" for a, b in piv.columns]
    piv = piv.reset_index()
    # per-symbol minute lookup
    idx = {}
    for r in piv.itertuples(index=False):
        idx[(r.symbol, int(r.m))] = r

    rows = []
    for r in spikes.itertuples():
        sym, ts, qv = r.symbol, int(r.ts), float(r.qv or 0)
        cur = idx.get((sym, ts))
        usd = (getattr(cur, "usd_BUY", 0.0) + getattr(cur, "usd_SELL", 0.0)) if cur else 0.0
        sell = getattr(cur, "usd_SELL", 0.0) if cur else 0.0
        nn = (getattr(cur, "n_BUY", 0.0) + getattr(cur, "n_SELL", 0.0)) if cur else 0.0
        mx = max(getattr(cur, "mx_BUY", 0.0), getattr(cur, "mx_SELL", 0.0)) if cur else 0.0
        pre = 0.0
        for k in range(1, 61):                 # the hour BEFORE the spike minute
            c = idx.get((sym, ts - k*MIN))
            if c:
                pre += getattr(c, "usd_BUY", 0.0) + getattr(c, "usd_SELL", 0.0)
        rows.append({
            "symbol": sym, "ts": ts,
            "liq_usd": usd,
            "liq_share": usd/qv if qv > 0 else 0.0,
            "liq_n": nn,
            "liq_sellshare": (sell/usd) if usd > 0 else 0.5,
            "liq_max": mx,
            "liq_pre60": pre,
            "liq_pre60_share": pre/qv if qv > 0 else 0.0,
            # is this minute a burst against the hour before it?
            "liq_burst": usd/(pre/60 + 1.0),
        })
    return pd.DataFrame(rows)


def main() -> int:
    liq = load_liq()
    print(f"liquidation symbol-minutes: {len(liq):,}  symbols {liq.symbol.nunique()}")
    print(f"  span {pd.Timestamp(liq.m.min(), unit='ms')} -> {pd.Timestamp(liq.m.max(), unit='ms')}")
    c = sqlite3.connect("file:live/live.db?mode=ro", uri=True)
    S = pd.read_sql("select venue, symbol, coin, ts, date, qv, pct_live, pct, "
                    "max_gain, bars, final, features from spikes "
                    "where venue='binance' and max_gain is not null", c)
    print(f"  live binance spikes: {len(S)}")
    F = build(S, liq)
    M = S.merge(F, on=["symbol", "ts"], how="left")
    M.to_parquet(OUT_DIR / "liq_features.parquet")
    print(f"\nbuilt {len(COLS)} features on {len(M)} spikes")
    print(f"  with any liquidation in the spike minute: {(M.liq_usd > 0).mean():.0%}")
    print(f"  with liquidations in the prior hour     : {(M.liq_pre60 > 0).mean():.0%}")
    print()
    G = M[(M.bars >= 1400) & M.max_gain.notna()].copy()
    G["win"] = G.max_gain >= 0.10
    print(f"=== univariate, on {len(G)} settled complete-window spikes ===")
    from scipy.stats import spearmanr
    print(f"  {'feature':<18}{'spearman':>10}{'p':>10}{'win if high':>13}{'win if low':>12}")
    for col in COLS:
        if G[col].nunique() < 5:
            print(f"  {col:<18}  too few distinct values")
            continue
        rho, p = spearmanr(G[col], G.max_gain)
        hi = G[G[col] >= G[col].quantile(0.75)]
        lo = G[G[col] <= G[col].quantile(0.25)]
        print(f"  {col:<18}{rho:>+10.3f}{p:>10.1e}{hi.win.mean()*100:>12.0f}%{lo.win.mean()*100:>11.0f}%")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
