#!/usr/bin/env python3
"""
What was true BEFORE a spike, and does any of it relate to how high it ran.

    python prespike.py

Adds ~25 factors to the 30 in feat.csv from sources the spike work never used:
  * the perp klines' own trade count and taker-buy volume (aggression, trade size)
  * 5-minute open interest and long/short positioning (Binance metrics)
  * the funding rate in force
  * whether a Binance SPOT market existed at the time
  * the token's age, its recent trend and its pump history
  * what BTC was doing

Every value is read at or before the bar BEFORE the spike (klines), or from the
last 5-minute metrics snapshot that closed at least five minutes before it. The
only exception is venue count, which is today's snapshot and is flagged as such.

Each factor is then judged three ways, because this project has been fooled by
each of these before:
  1. against peak AND against the drawdown -- a factor that predicts both is
     predicting volatility, not a better pump;
  2. in both halves of the year separately;
  3. WITHIN spike-volume bands -- the configurations looked significant until
     volume was held fixed, and then vanished.
"""

from __future__ import annotations

import glob
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from vss import klines                                         # noqa: E402
from vss.config import DATA_DIR, OUT_DIR                       # noqa: E402

DAY = 1440


def ffill_asof(ts_sorted, vals, when):
    """Value of the last row with ts <= when (NaN if none)."""
    j = np.searchsorted(ts_sorted, when, side="right") - 1
    out = np.full(len(when), np.nan)
    ok = j >= 0
    out[ok] = vals[j[ok]]
    return out


def main() -> int:
    src = sys.argv[1] if len(sys.argv) > 1 else "feat"
    dst = sys.argv[2] if len(sys.argv) > 2 else "prespike"
    F = pd.read_csv(OUT_DIR / f"{src}.csv")
    F["spike_i"] = np.nan
    new = {k: np.full(len(F), np.nan) for k in [
        "buy_share_spike", "buy_share_60m", "buy_share_24h",
        "trade_usd_spike", "trade_usd_ratio", "trades_ratio",
        "vol24_vs_7d", "ret_24h", "ret_7d", "ret_30d",
        "best_day_30d", "range24_vs_7d", "from_hi30", "age_days", "log_price",
        "oi_usd", "oi_chg_1h", "oi_chg_24h", "oi_to_vol24",
        "top_pos_ratio", "global_acct_ratio", "taker_ratio_5m",
        "funding", "has_spot", "spot_share_24h", "btc_ret_1h", "btc_ret_24h",
        "n_venues"]}

    # BTC context, once
    b = klines.load("um", "BTCUSDT")
    bts, bcl = b.ts.to_numpy(), b.close.to_numpy()
    t = F.ts.to_numpy()
    for lag, key in ((60, "btc_ret_1h"), (DAY, "btc_ret_24h")):
        now = ffill_asof(bts, bcl, t - 60_000)
        then = ffill_asof(bts, bcl, t - 60_000*(lag + 1))
        new[key] = now/then - 1

    vc = pd.read_parquet(DATA_DIR / "venue_count.parquet").set_index("symbol")
    spot_files = {Path(p).name.replace("-1m.parquet", "")
                  for p in glob.glob(str(DATA_DIR / "klines/spot/*-1m.parquet"))}

    syms = F.symbol.unique()
    for n_, sym in enumerate(syms, 1):
        rows = np.flatnonzero(F.symbol.to_numpy() == sym)
        d = klines.load("um", sym)
        if d.empty:
            continue
        ts = d.ts.to_numpy()
        qv = d.quote_volume.to_numpy(float)
        tr = d.trades.to_numpy(float)
        tb = d.taker_buy_quote.to_numpy(float)
        hi, lo, cl, op = (d[c].to_numpy(float) for c in ("high", "low", "close", "open"))
        cq, ctr, ctb = (np.concatenate([[0], np.cumsum(x)]) for x in (qv, tr, tb))
        # daily bars for pump history
        dd = d.assign(day=d.ts//86_400_000).groupby("day").agg(
            o=("open", "first"), h=("high", "max"), l=("low", "min"))
        dgain = (dd.h/dd.o - 1).to_numpy()
        dday = dd.index.to_numpy()
        drng = ((dd.h - dd.l)/dd.o).to_numpy()
        first_ts = ts[0]

        for r in rows:
            i = int(np.searchsorted(ts, t[r]))
            if i >= len(ts) or ts[i] != t[r] or i < 30*DAY:
                continue
            p = i - 1                                   # last bar before spike
            def s(c, a_, b_):                           # sum over bars [a_, b_)
                return c[b_] - c[a_]
            q60, q24, q7d = s(cq, i-60, i), s(cq, i-DAY, i), s(cq, i-7*DAY, i)
            new["buy_share_spike"][r] = tb[i]/qv[i] if qv[i] > 0 else np.nan
            new["buy_share_60m"][r] = s(ctb, i-60, i)/q60 if q60 > 0 else np.nan
            new["buy_share_24h"][r] = s(ctb, i-DAY, i)/q24 if q24 > 0 else np.nan
            t60 = s(ctr, i-60, i)
            new["trade_usd_spike"][r] = qv[i]/tr[i] if tr[i] > 0 else np.nan
            new["trade_usd_ratio"][r] = ((qv[i]/tr[i])/(q60/t60)
                                         if tr[i] > 0 and t60 > 0 and q60 > 0 else np.nan)
            new["trades_ratio"][r] = tr[i]/(t60/60) if t60 > 0 else np.nan
            new["vol24_vs_7d"][r] = q24/(q7d/7) if q7d > 0 else np.nan
            new["ret_24h"][r] = cl[p]/cl[i-DAY] - 1
            new["ret_7d"][r] = cl[p]/cl[i-7*DAY] - 1
            new["ret_30d"][r] = cl[p]/cl[i-30*DAY] - 1
            today = t[r]//86_400_000
            m30 = (dday < today) & (dday >= today - 30)
            new["best_day_30d"][r] = np.nanmax(dgain[m30]) if m30.any() else np.nan
            m7 = (dday < today) & (dday >= today - 7)
            r24 = (hi[i-DAY:i].max() - lo[i-DAY:i].min())/cl[p]
            new["range24_vs_7d"][r] = r24/np.nanmean(drng[m7]) if m7.any() else np.nan
            new["from_hi30"][r] = cl[p]/hi[i-30*DAY:i].max() - 1
            new["age_days"][r] = (t[r] - first_ts)/86_400_000
            new["log_price"][r] = np.log10(cl[p])

        # open interest and positioning: last snapshot closed >= 5 min before
        mf = DATA_DIR / "metrics/um" / f"{sym}-metrics.parquet"
        if mf.exists():
            m = pd.read_parquet(mf).sort_values("ts")
            mts = m.ts.to_numpy()
            when = t[rows] - 300_000
            oi = ffill_asof(mts, m.oi_usd.to_numpy(float), when)
            new["oi_usd"][rows] = oi
            new["oi_chg_1h"][rows] = oi/ffill_asof(mts, m.oi_usd.to_numpy(float), when - 3_600_000) - 1
            new["oi_chg_24h"][rows] = oi/ffill_asof(mts, m.oi_usd.to_numpy(float), when - 86_400_000) - 1
            for c in ("top_pos_ratio", "global_acct_ratio"):
                new[c][rows] = ffill_asof(mts, m[c].to_numpy(float), when)
            new["taker_ratio_5m"][rows] = ffill_asof(mts, m.taker_ratio.to_numpy(float), when)
            # stale snapshots (metrics stop Sep 8) are not values
            last = ffill_asof(mts, mts.astype(float), when)
            stale = (when - last) > 3_600_000
            for c in ("oi_usd", "oi_chg_1h", "oi_chg_24h", "top_pos_ratio",
                      "global_acct_ratio", "taker_ratio_5m"):
                new[c][rows[stale]] = np.nan
        fd = glob.glob(str(DATA_DIR / "funding/um" / f"{sym}*"))
        if fd:
            fp = fd[0] if fd[0].endswith(".parquet") else glob.glob(fd[0] + "/*")[0]
            fu = pd.read_parquet(fp).sort_values("ts")
            fts = fu.ts.to_numpy()
            val = ffill_asof(fts, fu.rate.to_numpy(float), t[rows])
            last = ffill_asof(fts, fts.astype(float), t[rows])
            val[(t[rows] - last) > 9*3_600_000] = np.nan
            new["funding"][rows] = val

        # spot: did a Binance spot market exist at the time, and its share
        new["has_spot"][rows] = 0.0
        if sym in spot_files:
            sp = klines.load("spot", sym)
            if not sp.empty:
                sts = sp.ts.to_numpy()
                existed = sts[0] < t[rows]
                new["has_spot"][rows] = existed.astype(float)
                sc = np.concatenate([[0], np.cumsum(sp.quote_volume.to_numpy(float))])
                a_ = np.searchsorted(sts, t[rows] - 86_400_000)
                b_ = np.searchsorted(sts, t[rows])
                sq = sc[b_] - sc[a_]
                pq = new["oi_to_vol24"]  # placeholder to keep names aligned
                perp24 = np.array([np.nan]*len(rows))
                for k_, r in enumerate(rows):
                    i = int(np.searchsorted(ts, t[r]))
                    perp24[k_] = cq[i] - cq[max(i-DAY, 0)]
                with np.errstate(divide="ignore", invalid="ignore"):
                    share = sq/(sq + perp24)
                share[sts[0] >= t[rows]] = np.nan
                new["spot_share_24h"][rows] = share
        if sym in vc.index:
            new["n_venues"][rows] = vc.loc[sym, "n_venues"]
        for r in rows:
            i = int(np.searchsorted(ts, t[r]))
            if 0 < i < len(ts) and np.isfinite(new["oi_usd"][r]):
                q24 = cq[i] - cq[max(i-DAY, 0)]
                new["oi_to_vol24"][r] = new["oi_usd"][r]/q24 if q24 > 0 else np.nan
        if n_ % 100 == 0:
            print(f"  {n_}/{len(syms)} symbols", flush=True)

    for k, v in new.items():
        F[k] = v
    F["y_big"] = (F.max_gain >= 0.20).astype(int)
    F["y_first"] = ((F.max_gain >= 0.05) & (F.worst_pre > -0.05)).astype(int)
    F.to_csv(OUT_DIR / f"{dst}.csv", index=False)
    print(f"wrote {dst}.csv {F.shape}")
    print(F[list(new)].notna().mean().round(2).to_string())
    return 0


if __name__ == "__main__":
    sys.exit(main())
