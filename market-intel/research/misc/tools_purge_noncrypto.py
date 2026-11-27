#!/usr/bin/env python3
"""
Remove tokenized stocks, ETFs, commodities and forex from the venue stores and
from the live database. They move on a different clock from crypto and rarely
run, so they are out of the universe (see live/venues.py).

    python tools_purge_noncrypto.py --dry-run
    python tools_purge_noncrypto.py
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import asyncio
import sqlite3
import sys
from pathlib import Path

import aiohttp
import ccxt

HERE = Path(__file__).resolve().parent
UA = {"User-Agent": "Mozilla/5.0 market-intel/1.0"}
BYBIT_SKIP = {"stock", "ETF", "commodity", "forex"}
ASTER_SKIP = {"STOCK", "ETF", "COMMODITIES"}
OKX_SKIP = {"3", "4"}
HL_SKIP = {"SPX"}


async def non_crypto() -> dict[str, set[str]]:
    out = {v: set() for v in ("bybit", "okx", "aster", "hyperliquid")}
    async with aiohttp.ClientSession(headers=UA) as s:
        async with s.get("https://api.bybit.com/v5/market/instruments-info",
                         params={"category": "linear", "limit": 1000}) as r:
            for x in (await r.json())["result"]["list"]:
                if x.get("symbolType") in BYBIT_SKIP:
                    out["bybit"].add(x["symbol"])
        async with s.get("https://www.okx.com/api/v5/public/instruments",
                         params={"instType": "SWAP"}) as r:
            for x in (await r.json())["data"]:
                if x.get("instCategory") in OKX_SKIP:
                    out["okx"].add(x["instId"])
    info = None
    for attempt in range(5):                                   # Aster resets connections at random
        try:
            info = ccxt.aster({"timeout": 20000}).fapiPublicGetV1ExchangeInfo()
            break
        except Exception as e:                                 # noqa: BLE001
            print(f"  aster listing attempt {attempt+1}: {str(e)[:70]}")
            import time as _t; _t.sleep(3*(attempt + 1))
    if info is None:
        raise SystemExit("could not read the Aster listing; nothing changed")
    for x in info["symbols"]:
        if {str(v).upper() for v in (x.get("underlyingSubType") or [])} & ASTER_SKIP:
            out["aster"].add(x["symbol"])
    out["hyperliquid"] = set(HL_SKIP)
    return out


def main() -> int:
    dry = "--dry-run" in sys.argv
    skip = asyncio.run(non_crypto())
    freed, files, rows = 0, 0, 0
    db = sqlite3.connect(HERE / "live" / "live.db")
    for venue, syms in skip.items():
        for sym in syms:
            p = HERE / "data" / "klines" / venue / f"{sym}-1m.parquet"
            if p.exists():
                freed += p.stat().st_size
                files += 1
                if not dry:
                    p.unlink()
        n = db.execute("select count(*) from spikes where venue=? and symbol in (%s)"
                       % ",".join("?"*len(syms)), [venue, *syms]).fetchone()[0] if syms else 0
        rows += n
        if n and not dry:
            db.execute("delete from spikes where venue=? and symbol in (%s)"
                       % ",".join("?"*len(syms)), [venue, *syms])
        print(f"  {venue:<12} {len(syms):>4} non-crypto symbols, {n} spike rows")
    if not dry:
        db.commit()
        db.execute("vacuum")
    print(f"{'would free' if dry else 'freed'} {freed/1e9:.2f} GB in {files} files; "
          f"{'would delete' if dry else 'deleted'} {rows} spike rows")
    return 0


if __name__ == "__main__":
    sys.exit(main())
