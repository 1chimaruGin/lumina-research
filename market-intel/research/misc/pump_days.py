#!/usr/bin/env python3
"""
Build the table of every >=30% single-day move, with market context.

    python pump_days.py

A descriptive study, not a predictor. The question is what these days have in
common: when they happen, what the rest of the market is doing, which coins they
happen to, and what the tape looks like before and after.

Definition: a coin-day where the intraday HIGH is at least 30% above that day's
OPEN, on UTC days. High-vs-open rather than close-vs-close, because a coin that
runs 40% and gives it all back still pumped — and whether it holds is one of the
things worth measuring rather than assuming.

Two tables are produced:

    events   one row per coin-day, with the coin's own state going in (age,
             size, liquidity, spot listing, prior returns, open interest) and
             what happened after
    market   one row per UTC day: BTC's move, how many coins pumped, breadth,
             aggregate positioning and open interest — the state of the whole
             tape, so a pump can be placed in its context rather than described
             in isolation

Everything describing the coin BEFORE the move is computed from days strictly
earlier, so the same table can later be used for prediction without rebuilding.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from vss import klines, metrics                               # noqa: E402
from vss.config import DATA_DIR                               # noqa: E402


def daily(sym: str) -> pd.DataFrame | None:
    """1m bars -> one row per UTC day."""
    try:
        d = klines.load("um", sym)
    except Exception:                                          # noqa: BLE001
        return None
    if len(d) < 20 * 1440:
        return None
    d = d[["ts", "open", "high", "low", "close", "quote_volume"]].copy()
    d["day"] = d["ts"] // 86_400_000
    g = d.groupby("day")
    out = pd.DataFrame({
        "open": g["open"].first(), "high": g["high"].max(),
        "low": g["low"].min(), "close": g["close"].last(),
        "qv": g["quote_volume"].sum(), "bars": g.size(),
    })
    out = out[out["bars"] >= 1200]            # drop partial days
    if len(out) < 40:
        return None
    out["symbol"] = sym
    out = out.reset_index()
    o = out["open"].to_numpy(); h = out["high"].to_numpy()
    c = out["close"].to_numpy(); qv = out["qv"].to_numpy()
    out["gain_hi"] = np.where(o > 0, h / o - 1.0, np.nan)
    out["ret_cc"] = pd.Series(c).pct_change().to_numpy()
    out["ret_oc"] = np.where(o > 0, c / o - 1.0, np.nan)
    out["gave_back"] = out["gain_hi"] - out["ret_oc"]
    # state going IN: strictly prior days only
    s = pd.Series(qv)
    out["qv_prev"] = s.shift(1)
    out["qv_ma20"] = s.shift(1).rolling(20, min_periods=5).mean()
    out["qv_ratio"] = out["qv"] / out["qv_ma20"].replace(0, np.nan)
    cs = pd.Series(c)
    out["ret_prior_1d"] = cs.shift(1).pct_change().to_numpy()
    out["ret_prior_7d"] = (cs.shift(1) / cs.shift(8) - 1.0).to_numpy()
    out["ret_prior_30d"] = (cs.shift(1) / cs.shift(31) - 1.0).to_numpy()
    out["rvol_30d"] = cs.pct_change().shift(1).rolling(30, min_periods=10).std().to_numpy()
    hi30 = pd.Series(h).shift(1).rolling(30, min_periods=5).max()
    out["dd_from_30d_high"] = c / hi30 - 1.0
    out["age_days"] = np.arange(len(out))
    out["mcap_proxy"] = c * qv
    # aftermath
    out["ret_next_1d"] = pd.Series(out["ret_cc"]).shift(-1).to_numpy()
    out["ret_next_7d"] = (cs.shift(-7) / cs - 1.0).to_numpy()
    fwd_hi = pd.Series(h).shift(-1).rolling(7, min_periods=1).max().shift(-6)
    out["fwd7_hi_gain"] = fwd_hi / c - 1.0
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--threshold", type=float, default=0.30)
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args()

    syms = klines.stored_symbols("um")
    if a.limit:
        syms = syms[:a.limit]
    parts = []
    for k, s in enumerate(syms, 1):
        r = daily(s)
        if r is not None:
            parts.append(r)
        if k % 80 == 0:
            print(f"  {k}/{len(syms)} symbols, "
                  f"{sum(len(p) for p in parts):,} coin-days", flush=True)
    D = pd.concat(parts).reset_index(drop=True)
    D["date"] = pd.to_datetime(D["day"] * 86_400_000, unit="ms", utc=True)

    # spot listing, from the existing store
    spot = set(klines.stored_symbols("spot"))
    D["has_spot"] = D["symbol"].isin(spot).astype(int)

    # open interest / positioning, daily last value per coin
    mrows = []
    for k, s in enumerate(syms, 1):
        try:
            m = metrics.load("um", s)
        except Exception:                                      # noqa: BLE001
            continue
        if m is None or not len(m):
            continue
        m = m.copy()
        m["day"] = m["ts"] // 86_400_000
        g = m.groupby("day").last()
        mrows.append(pd.DataFrame({
            "symbol": s, "day": g.index,
            "oi_usd": g["oi_usd"].to_numpy(),
            "global_acct_ratio": g["global_acct_ratio"].to_numpy(),
            "top_pos_ratio": g["top_pos_ratio"].to_numpy(),
            "taker_ratio": g["taker_ratio"].to_numpy(),
        }))
    if mrows:
        M = pd.concat(mrows)
        M["oi_chg_1d"] = M.groupby("symbol")["oi_usd"].pct_change()
        D = D.merge(M, on=["symbol", "day"], how="left")
        D["oi_chg_prev"] = D.groupby("symbol")["oi_chg_1d"].shift(1)
    D["is_pump"] = (D["gain_hi"] >= a.threshold).astype(int)
    D.to_parquet(DATA_DIR / "daily_panel.parquet", index=False)

    # ── market-level table ────────────────────────────────────────────────
    btc = D[D["symbol"] == "BTCUSDT"].set_index("day")
    mk = D.groupby("day").agg(
        n_coins=("symbol", "size"),
        n_pump=("is_pump", "sum"),
        med_ret=("ret_cc", "median"),
        pct_up=("ret_cc", lambda s: float((s > 0).mean())),
        med_gain_hi=("gain_hi", "median"),
        tot_qv=("qv", "sum"),
        med_gar=("global_acct_ratio", "median"),
        med_oi_chg=("oi_chg_1d", "median"),
    )
    mk["pump_rate"] = mk["n_pump"] / mk["n_coins"]
    for c, src in (("btc_ret", "ret_cc"), ("btc_gain_hi", "gain_hi"),
                   ("btc_ret_prior_7d", "ret_prior_7d"),
                   ("btc_rvol_30d", "rvol_30d")):
        mk[c] = btc[src].reindex(mk.index)
    mk["btc_ret_7d_fwd"] = mk["btc_ret"].rolling(7).sum().shift(-6)
    mk["date"] = pd.to_datetime(mk.index * 86_400_000, unit="ms", utc=True)
    mk = mk.reset_index()
    mk.to_parquet(DATA_DIR / "market_daily.parquet", index=False)

    ev = D[D["is_pump"] == 1]
    print(f"\n{len(D):,} coin-days | {D['symbol'].nunique()} coins | "
          f"{D['day'].nunique()} days")
    print(f"{len(ev):,} pump events (>= +{a.threshold:.0%} open-to-high) "
          f"= {100*len(ev)/len(D):.2f}% of coin-days")
    print(f"{ev['symbol'].nunique()} distinct coins pumped at least once "
          f"({100*ev['symbol'].nunique()/D['symbol'].nunique():.0f}% of universe)")
    print(f"pumps per day: median {mk['n_pump'].median():.0f}, "
          f"max {mk['n_pump'].max():.0f}, zero on "
          f"{(mk['n_pump']==0).sum()} of {len(mk)} days")
    print(f"\n-> {DATA_DIR / 'daily_panel.parquet'}")
    print(f"-> {DATA_DIR / 'market_daily.parquet'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
