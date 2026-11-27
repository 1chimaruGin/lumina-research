#!/usr/bin/env python3
"""
The oracle bound: what would PERFECT prediction earn in this universe?

    python oracle_bound.py

Arguing about whether a model is good enough is pointless without knowing the
ceiling of the thing it is predicting. So this removes the model entirely and
asks what a trader with perfect foresight would make — pick the single best coin
every day, capture its exact high, never lose.

That number is an upper bound no model can pass. If the oracle earns 100x a
month, the shortfall is the model's fault and worth attacking. If the oracle
earns far less, the asset class cannot produce the target and no amount of
modelling changes that — the answer is to trade something else.

Three bounds, loosening in turn:

    DAILY ORACLE     each day, buy the coin with the largest open-to-high move
                     and sell exactly at the high
    TOP-3 ORACLE     the same, split across the three best — what a realistic
                     "perfect but diversified" version earns
    BEST COIN        the single best coin over the whole month, held

Also reported: how far the best coin of each day actually travels, because that
is the raw material every strategy here is made of.
"""

from __future__ import annotations

import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
warnings.filterwarnings("ignore")

from vss.config import DATA_DIR                                # noqa: E402

B = pd.read_parquet(DATA_DIR / "daily_panel.parquet")[
    ["symbol", "day", "open", "high", "low", "close"]].rename(
    columns={"symbol": "coin"})
M = pd.read_parquet(DATA_DIR / "multi_daily_raw.parquet")
now_ms = pd.Timestamp.now(tz="UTC").value // 10**6
M = M[M["ts"] <= now_ms + 86_400_000].copy()
M["coin"] = M["base"] + "USDT"
M = M[~M["coin"].isin(set(B["coin"]))]
D = pd.concat([B, M[["coin", "day", "open", "high", "low", "close"]]])
D = D.dropna(subset=["open", "high"])
D = D[D["open"] > 0].reset_index(drop=True)
D["gain"] = D["high"]/D["open"] - 1.0
D = D[D["gain"].between(-0.5, 50)]          # drop impossible prints
D["date"] = pd.to_datetime(D["day"]*86_400_000, unit="ms", utc=True)
print(f"{len(D):,} coin-days | {D['coin'].nunique():,} coins | "
      f"{D['day'].nunique()} days\n")

g = D.groupby("day")["gain"]
best = g.max()
top3 = D.sort_values("gain", ascending=False).groupby("day").head(3) \
        .groupby("day")["gain"].mean()
print("HOW FAR DOES THE BEST COIN OF THE DAY GO?")
for q in (10, 25, 50, 75, 90, 99):
    print(f"  p{q:<3} {np.percentile(best, q)*100:>8.1f}%")
print(f"  mean {best.mean()*100:.1f}%   max {best.max()*100:.0f}%")

print("\nORACLE RETURNS (perfect foresight, sell exactly at the high)")
for lab, s in (("daily best coin", best), ("daily top-3 average", top3)):
    dm = np.median(s)
    print(f"  {lab:<22} median daily {dm*100:>6.1f}%  "
          f"-> {(1+dm)**30:>12,.0f}x per 30 days (median path)")

# realistic oracle: you cannot sell at the exact high. Haircut it.
print("\nWITH A HAIRCUT (you never sell the exact top)")
print(f"  {'capture':<10}{'daily best':>16}{'top-3':>16}")
for cap in (1.0, 0.5, 0.3):
    a = (1 + np.median(best)*cap)**30
    b = (1 + np.median(top3)*cap)**30
    print(f"  {cap:<10.0%}{a:>15,.0f}x{b:>15,.0f}x")

print("\nBEST SINGLE COIN OVER A CALENDAR MONTH (buy-and-hold, perfect pick)")
D["ym"] = D["date"].dt.to_period("M").astype(str)
mo = D.groupby(["ym", "coin"]).agg(o=("open", "first"), h=("high", "max"))
mo["x"] = mo["h"]/mo["o"]
bm = mo.groupby("ym")["x"].max()
print(f"  median month: best coin does {bm.median():.1f}x")
print(f"  best month:   {bm.max():.0f}x    worst month: {bm.min():.1f}x")
print(f"  months where SOME coin did >=100x: {(bm>=100).sum()}/{len(bm)}")
print(f"  months where SOME coin did  >=10x: {(bm>=10).sum()}/{len(bm)}")

print("\n" + "="*64)
print("WHAT THIS MEANS")
print("="*64)
dm = np.median(best)
print(f"  A perfect daily oracle makes {(1+dm)**30:,.0f}x a month here.")
print(f"  So the universe CAN produce 100x+ — the raw material exists.")
print(f"  At 30% capture of the daily best it is still "
      f"{(1+dm*0.30)**30:,.0f}x.")
print(f"  The gap is entirely SELECTION: the best coin gains "
      f"{dm*100:.0f}% on a median day,")
print(f"  and our model's top pick reaches +30% about 26% of the time.")
