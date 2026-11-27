#!/usr/bin/env python3
"""
§4.35/§4.37 public funding history: Binance USDT perps (all store symbols) and Hyperliquid (coins on both),
plus Hyperliquid daily closes. Writes out/funding_bin.parquet, out/funding_hl.parquet, out/hl_daily.parquet.
Resumable: per-symbol parts are cached under out/funding_parts/.
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))

import json, os, time, urllib.request

import pandas as pd

from vss.config import DATA_DIR, OUT_DIR

START = 1722470400000          # 2024-08-01 (Binance archive)
HL_START = 1738368000000       # 2025-02-01 (Hyperliquid API; slow on purpose so the live app keeps its rate budget)
PARTS = OUT_DIR / "funding_parts"; PARTS.mkdir(exist_ok=True)


def get(url, body=None):
    for a in range(6):
        try:
            req = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json", "User-Agent": "research-client"})
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read())
        except Exception as e:
            time.sleep(5*(a + 1))
    raise RuntimeError(url)


def _unused_binance_rest(sym):
    f = PARTS / f"bin_{sym}.parquet"
    if f.exists():
        return pd.read_parquet(f)
    out, t = [], START
    while True:
        x = get(f"https://fapi.binance.com/fapi/v1/fundingRate?symbol={sym}&startTime={t}&limit=1000")
        time.sleep(0.7)
        if not x:
            break
        out += x
        if len(x) < 1000:
            break
        t = x[-1]["fundingTime"] + 1
    d = pd.DataFrame([(r["fundingTime"], float(r["fundingRate"])) for r in out], columns=["ts", "rate"]); d["symbol"] = sym
    d.to_parquet(f, index=False); return d


def hl_name(sym):
    b = sym[:-4]
    return "k" + b[4:] if b.startswith("1000") and not b.startswith("1000000") else b


def hyperliquid(coin):
    f = PARTS / f"hl_{coin}.parquet"
    if f.exists():
        return pd.read_parquet(f)
    out, t = [], HL_START
    while True:
        x = get("https://api.hyperliquid.xyz/info", {"type": "fundingHistory", "coin": coin, "startTime": t})
        time.sleep(2.5)
        if not x:
            break
        out += x
        if len(x) < 500:
            break
        t = x[-1]["time"] + 1
    d = pd.DataFrame([(r["time"], float(r["fundingRate"])) for r in out], columns=["ts", "rate"]); d["coin"] = coin
    c = get("https://api.hyperliquid.xyz/info", {"type": "candleSnapshot", "req": {"coin": coin, "interval": "1d", "startTime": START,
                                                                                  "endTime": int(time.time()*1000)}})
    time.sleep(0.4)
    k = pd.DataFrame([(r["t"], float(r["c"])) for r in c], columns=["ts", "close"]); k["coin"] = coin
    k.to_parquet(PARTS / f"hlk_{coin}.parquet", index=False)
    d.to_parquet(f, index=False); return d


def main():
    syms = sorted(p.split("-1m")[0] for p in os.listdir(DATA_DIR / "klines" / "um") if p.endswith("-1m.parquet"))
    meta = get("https://api.hyperliquid.xyz/info", {"type": "meta"})
    hl = {u["name"] for u in meta["universe"]}
    both = [(s, hl_name(s)) for s in syms if hl_name(s) in hl]
    print(f"{len(syms)} binance symbols; {len(both)} also on hyperliquid", flush=True)
    # Binance from the monthly archive on data.binance.vision (no API weight; the REST endpoint 403s on bulk history)
    import asyncio
    from datetime import date
    from vss import funding
    if not (OUT_DIR / "funding_bin.parquet").exists():
        asyncio.run(funding.download_many("um", syms, date(2024, 8, 1), date(2026, 10, 31), concurrency=6))
        pd.concat([funding.load("um", s).assign(symbol=s) for s in syms]).to_parquet(OUT_DIR / "funding_bin.parquet", index=False)
    print("saved out/funding_bin.parquet", flush=True)
    for n, (s, c) in enumerate(both):
        hyperliquid(c)
        if n % 20 == 0:
            print(f"  hyperliquid {n}/{len(both)}", flush=True)
    H = pd.concat([pd.read_parquet(PARTS / f"hl_{c}.parquet").assign(symbol=s) for s, c in both])
    H.to_parquet(OUT_DIR / "funding_hl.parquet", index=False)
    K = pd.concat([pd.read_parquet(PARTS / f"hlk_{c}.parquet").assign(symbol=s) for s, c in both])
    K.to_parquet(OUT_DIR / "hl_daily.parquet", index=False)
    print("saved out/funding_hl.parquet, out/hl_daily.parquet", flush=True)


if __name__ == "__main__":
    main()
