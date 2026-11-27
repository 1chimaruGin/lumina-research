#!/usr/bin/env python3
"""
Fetch the POST-spike on-chain transfer window for the pilot moves.

    python fetch_post_chain.py            # all pilot moves, resumable
    python fetch_post_chain.py --limit 20

Every on-chain window on disk ends AT a spike -- the earlier work was all
pre-spike prediction. The exit question needs the other side, so this fetches
[spike, spike + 24h] by calling the same window helpers with
`end_ts_ms = spike + 24h, days = 1.0`. The cache tag therefore differs from the
pre-spike files and cannot collide with them.

Resumable: the helpers cache per (platform, contract, tag), so a second run
skips whatever already landed.

Known limit: a busy token hits the transfer page cap (~20k rows) and the window
comes back short of the full 24 hours -- the 4USDT test covered 21.5h. Features
at late checkpoints must therefore tolerate a missing tail rather than treat it
as zero activity.
"""

from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import argparse
import asyncio
import json
import time

import aiohttp
import pandas as pd

from vss import chain
from vss.config import OUT_DIR

DAY = 86_400_000
# Everything goes through Alchemy. The first run routed ethereum/base/polygon
# to the public Blockscout instances, which returned nothing and cached nothing
# -- 189 of 189 ethereum moves and all of base and polygon came back empty,
# leaving the pilot accidentally BSC-only. Alchemy covers all five chains
# (ALCHEMY_NET) and an ethereum probe returns transfers fine.
BLOCKSCOUT: set = set()


async def one(al, bs, s, plat: str, con: str, ts: int, sem) -> int:
    async with sem:
        for attempt in range(3):
            try:
                if plat in BLOCKSCOUT and bs is not None:
                    d = await chain.window_transfers(bs, s, plat, con, ts + DAY, 1)
                else:
                    d = await chain.alchemy_window(al, s, plat, con, ts + DAY, 1.0)
                return len(d)
            except Exception:                                   # noqa: BLE001
                await asyncio.sleep(2*(attempt + 1))
        return -1


async def run(jobs: list[tuple], conc: int) -> None:
    al = chain.Alchemy(chain.alchemy_key())
    bs = chain.Blockscout() if hasattr(chain, "Blockscout") else None
    sem = asyncio.Semaphore(conc)
    ok = fail = 0
    t0 = time.time()
    async with aiohttp.ClientSession() as s:
        for i in range(0, len(jobs), 20):
            batch = jobs[i:i+20]
            got = await asyncio.gather(*[one(al, bs, s, p, c, t, sem)
                                         for p, c, t in batch])
            ok += sum(1 for g in got if g >= 0)
            fail += sum(1 for g in got if g < 0)
            el = time.time() - t0
            print(f"  {min(i+20, len(jobs))}/{len(jobs)}  ok={ok} fail={fail}  "
                  f"{el/60:.1f}min elapsed", flush=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args()
    C = json.load(open("data/contracts.json"))
    P = pd.read_parquet(OUT_DIR / "pilot_moves.parquet")
    jobs = []
    for r in P.itertuples():
        con = ((C.get(r.base) or {}).get("platforms") or {}).get(r.chain)
        if con:
            jobs.append((r.chain, con.lower(), int(r.ts)))
    jobs = list(dict.fromkeys(jobs))
    if a.limit:
        jobs = jobs[:a.limit]
    print(f"fetching {len(jobs)} post-spike windows "
          f"({len(set(j[1] for j in jobs))} contracts)")
    asyncio.run(run(jobs, 4))
    print("DONE")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
