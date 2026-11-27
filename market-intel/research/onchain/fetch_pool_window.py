#!/usr/bin/env python3
"""
§4.23: fetch [ts - 44 h, ts + 4 h] transfers for every pool-A spike (2025-03 -> 2026-11-11) whose token is on
BSC / Ethereum / Base / Arbitrum, via the same Alchemy helper as every other window (cache tag al_<end>_2.0d).

    python research/onchain/fetch_pool_window.py            # resumable: cached windows are skipped
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import asyncio
import time

import aiohttp
import pandas as pd

from vss import chain
from vss.config import OUT_DIR

H4 = 4*3600*1000


async def one(al, s, plat, con, end, sem) -> int:
    async with sem:
        for attempt in range(3):
            try:
                return len(await chain.alchemy_window(al, s, plat, con, end, 2.0))
            except Exception:                                   # noqa: BLE001
                await asyncio.sleep(2*(attempt + 1))
        return -1


async def run(jobs) -> None:
    al = chain.Alchemy(chain.alchemy_key())
    sem = asyncio.Semaphore(4); ok = fail = 0; t0 = time.time()
    async with aiohttp.ClientSession() as s:
        for i in range(0, len(jobs), 20):
            got = await asyncio.gather(*[one(al, s, p, c, e, sem) for p, c, e in jobs[i:i+20]])
            ok += sum(g >= 0 for g in got); fail += sum(g < 0 for g in got)
            print(f"  {min(i+20, len(jobs))}/{len(jobs)}  ok={ok} fail={fail}  {(time.time()-t0)/60:.1f} min  "
                  f"calls={al.stats['calls']} 429s={al.stats['rate_limited']}", flush=True)


def main() -> int:
    R = pd.read_parquet(OUT_DIR / "direction_rows.parquet")
    R = R[(R.pct_m >= 0.85) & R.lres.notna() & (R.month >= "2025-03")]
    reach = chain.alchemy_reachable(chain.load_contracts())
    jobs = []
    for r in R.itertuples():
        base = r.symbol.removesuffix("USDT").lstrip("1").lstrip("0") if r.symbol.startswith("1000") else r.symbol.removesuffix("USDT")
        if base in reach:
            plat, con = reach[base]
            jobs.append((plat, con, int(r.ts) + H4))
    jobs = list(dict.fromkeys(jobs))
    print(f"{len(R):,} pool-A spikes, {len(jobs):,} reachable windows, {len({j[1] for j in jobs})} contracts", flush=True)
    asyncio.run(run(jobs))
    print("DONE")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
