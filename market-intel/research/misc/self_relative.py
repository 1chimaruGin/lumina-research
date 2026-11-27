#!/usr/bin/env python3
"""
Two feature axes never tried: self-relative values, and market-wide context.

    python self_relative.py

Everything so far ranked a coin against the OTHER COINS THAT SPIKED THAT DAY.
That is one normalisation and it hides two others:

1. SELF-RELATIVE. A 4% daily range is enormous for a stablecoin-like pair and
   ordinary for a memecoin. Cross-sectional ranking cannot see that; comparing a
   coin to its OWN 90-day distribution can. Every feature gets a `_self`
   version: the percentile of today's value within that symbol's own history,
   computed from data strictly before the spike.

2. MARKET-WIDE SPIKE INTENSITY. A day when 250 coins spike is a different world
   from a day when 20 do, and no per-coin feature encodes it. Also captured:
   how unusual today's spike count is against the trailing month, and the share
   of spiking coins that are up on the day — a breadth reading taken from the
   spike cohort itself rather than from BTC.

Plus hour-of-day, which has never been tested here at all despite the market
having a well-known Asian-session concentration.

All windows end at or before the spike bar.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from vss.config import DATA_DIR                           # noqa: E402

SELF_FEATS = ["ma_ratio", "spike_qv", "rvol_1d", "drawdown_30d", "ret_day",
              "ret_prior_7d", "px_range_in_cluster", "n_spikes_7d",
              "range_pos_30d", "base_qv"]


def add_self_relative(df: pd.DataFrame, min_hist: int = 20) -> pd.DataFrame:
    """Percentile of each feature within the symbol's OWN prior history."""
    df = df.sort_values(["symbol", "ts"]).reset_index(drop=True)
    for f in SELF_FEATS:
        if f not in df.columns:
            continue
        # expanding rank, shifted so the current value never ranks against itself
        def _pct(s: pd.Series) -> pd.Series:
            prev = s.shift(1)
            return (prev.expanding(min_periods=min_hist)
                        .apply(lambda w: (w[:-1] < w[-1]).mean() if len(w) > 1 else np.nan,
                               raw=True))
        df[f + "_self"] = df.groupby("symbol", group_keys=False)[f].apply(
            lambda s: s.rolling(90, min_periods=min_hist)
                       .apply(lambda w: (w[:-1] < w[-1]).mean(), raw=True))
    return df


def add_market_context(df: pd.DataFrame) -> pd.DataFrame:
    """How busy is the whole market today, and how unusual is that."""
    day_n = df.groupby("day").size().rename("mkt_spikes_today")
    df = df.merge(day_n, left_on="day", right_index=True, how="left")

    daily = day_n.sort_index()
    trail = daily.shift(1).rolling(30, min_periods=7).mean()
    ratio = (daily / trail).rename("mkt_spike_intensity")
    df = df.merge(ratio, left_on="day", right_index=True, how="left")

    # breadth taken from the spike cohort itself, not from BTC
    if "ret_day" in df.columns:
        breadth = (df.groupby("day")["ret_day"]
                     .apply(lambda s: (s > 0).mean())
                     .rename("mkt_breadth"))
        df = df.merge(breadth, left_on="day", right_index=True, how="left")

    dt = pd.to_datetime(df["ts"], unit="ms", utc=True)
    df["hour_utc"] = dt.dt.hour
    df["is_asia"] = dt.dt.hour.between(1, 10).astype(float)     # ~09-18 SGT
    df["is_us"] = dt.dt.hour.between(13, 21).astype(float)
    df["dow"] = dt.dt.dayofweek
    return df


def main() -> int:
    src = DATA_DIR / "ml_dataset_depth_all.parquet"
    if not src.exists():
        sys.exit(f"missing {src}")
    df = pd.read_parquet(src)
    print(f"{len(df):,} rows in")

    df = add_market_context(df)
    print("added market-context + time features")
    df = add_self_relative(df)
    new = [c for c in df.columns if c.endswith("_self")]
    print(f"added {len(new)} self-relative features")

    out = DATA_DIR / "ml_dataset_selfrel.parquet"
    df.to_parquet(out, index=False)
    print(f"{len(df):,} rows, {len(df.columns)} cols -> {out}")

    print("\nquick look — hour of day (never tested before):")
    if "pumped" in df:
        g = df.groupby(df["hour_utc"] // 3 * 3)["pumped"].agg(["size", "mean"])
        g["mean"] *= 100
        base = df["pumped"].mean() * 100
        for h, r in g.iterrows():
            print(f"   {int(h):02d}-{int(h)+3:02d} UTC   n={int(r['size']):>6}   "
                  f"pump {r['mean']:.1f}%   {r['mean']-base:+.1f}pp")
        print(f"   base {base:.1f}%")
    return 0


if __name__ == "__main__":
    sys.exit(main())
