#!/usr/bin/env python3
"""
Fetch aggTrades for every spike in prespike.csv: the spike day, plus the day
before when the spike is early enough that a 6-hour look-back crosses midnight,
plus the day after when the 60-minute look-forward does. Cached per symbol-day
under data/aggtrades/um/, so a rerun only fetches what is missing.
"""

from __future__ import annotations

import asyncio
import sys
import time
from datetime import timedelta
from pathlib import Path

import aiohttp
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from vss import whales                                         # noqa: E402
from vss.config import OUT_DIR                                 # noqa: E402


async def main() -> int:
    P = pd.read_csv(OUT_DIR / "prespike.csv")
    t = pd.to_datetime(P.ts, unit="ms", utc=True)
    need = set()
    for s, ti in zip(P.symbol, t):
        d = ti.date()
        need.add((s, d))
        # the big-order threshold is the token's own p99 over the 24 h before
        # the spike, which reaches into the previous day for any spike before
        # 23:59 -- so the previous day is always needed, not only for early ones
        need.add((s, d - timedelta(days=1)))
        if ti.hour == 23:
            need.add((s, d + timedelta(days=1)))
    todo = [x for x in sorted(need) if not whales.cache_path("um", *x).exists()]
    print(f"{len(need)} symbol-days needed, {len(todo)} to fetch", flush=True)
    sem = asyncio.Semaphore(8)
    done = {"ok": 0, "empty": 0}
    t0 = time.time()
    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=16)) as sess:
        async def one(x):
            df = await whales.fetch_day(sess, "um", x[0], x[1], sem)
            done["ok" if not df.empty else "empty"] += 1
        for i in range(0, len(todo), 64):
            await asyncio.gather(*(one(x) for x in todo[i:i+64]))
            n = done["ok"] + done["empty"]
            el = time.time() - t0
            print(f"  {n}/{len(todo)} | {done['empty']} unavailable | "
                  f"ETA {el/n*(len(todo)-n)/60:.0f} min", flush=True)
    print(f"FINISHED: {done['ok']} fetched, {done['empty']} unavailable")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
