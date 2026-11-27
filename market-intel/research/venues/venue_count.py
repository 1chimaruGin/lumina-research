#!/usr/bin/env python3
"""
How many exchanges list this coin, and does it matter?

    python venue_count.py

`spot_exists` turned out to be the strongest single feature found so far: coins
with no Binance spot pair pump three times as often, and the effect survives
controlling for age and size. The natural reading is that a coin nobody has
listed properly is a coin with no arbitrage anchor and no natural sellers.

If that reading is right, then "listed on Binance spot: yes/no" is a crude
one-bit version of a richer measure — how many venues list it at all. A name on
one obscure exchange and a name on fifteen are different animals, and the
current feature set cannot tell them apart.

CCXT exposes each exchange's market list over public endpoints, no key needed.
This is a POINT-IN-TIME snapshot, which is the honest limitation: it reflects
listings today, not on the spike day. That biases toward the present — a coin
listed everywhere now may have been obscure a year ago — so it is tested as a
static coin-level attribute and read with that caveat rather than treated as a
time-varying feature.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import ccxt                                                   # noqa: E402

from vss import klines                                        # noqa: E402
from vss.config import DATA_DIR                               # noqa: E402

VENUES = ["binance", "bybit", "okx", "gate", "mexc", "kucoin", "bitget",
          "htx", "kraken", "coinbase", "bingx", "cryptocom"]

perps = klines.stored_symbols("um")
bases = {s: s[:-4] for s in perps if s.endswith("USDT")}
print(f"{len(bases)} coins to look up across {len(VENUES)} venues\n", flush=True)

listed: dict[str, set[str]] = {b: set() for b in bases.values()}
spot_listed: dict[str, set[str]] = {b: set() for b in bases.values()}
for v in VENUES:
    try:
        ex = getattr(ccxt, v)({"enableRateLimit": True, "timeout": 30000})
        mk = ex.load_markets()
    except Exception as e:                                     # noqa: BLE001
        print(f"  {v:<12} FAILED ({str(e)[:60]})", flush=True)
        continue
    hit = shit = 0
    for m in mk.values():
        b = (m.get("base") or "").upper()
        if b in listed:
            listed[b].add(v)
            hit += 1
            if m.get("spot"):
                spot_listed[b].add(v)
                shit += 1
    print(f"  {v:<12} {len(mk):>6} markets | {hit:>5} match our coins "
          f"| {shit:>5} spot", flush=True)

rows = [{"base": b, "symbol": s,
         "n_venues": len(listed[b]), "n_spot_venues": len(spot_listed[b]),
         "venues": ",".join(sorted(listed[b]))}
        for s, b in bases.items()]
V = pd.DataFrame(rows)
V.to_parquet(DATA_DIR / "venue_count.parquet", index=False)
print(f"\nvenue counts: median {V.n_venues.median():.0f}, "
      f"range {V.n_venues.min()}-{V.n_venues.max()}")
print(V.n_venues.value_counts().sort_index().to_string())

# does it relate to pumping?
df = pd.read_parquet(DATA_DIR / "ml_dataset_depth_all.parquet")
sf = pd.read_parquet(DATA_DIR / "spot_features.parquet")[["symbol", "ts", "Y"]]
d = df.merge(sf, on=["symbol", "ts"], how="inner").merge(
    V[["symbol", "n_venues", "n_spot_venues"]], on="symbol", how="left")
print(f"\nPUMP RATE BY NUMBER OF VENUES ({len(d):,} events)")
d["vb"] = pd.cut(d["n_venues"], [-1, 2, 4, 6, 8, 20],
                 labels=["<=2", "3-4", "5-6", "7-8", "9+"])
g = d.groupby("vb", observed=True)["Y"].agg(["mean", "count"])
for k, r in g.iterrows():
    print(f"  {str(k):<6} n={int(r['count']):>6}  pumped {r['mean']*100:5.2f}%")
print(f"\n-> {DATA_DIR / 'venue_count.parquet'}")
