#!/usr/bin/env python3
"""
Fill the gap between the daily archives and now, over REST.

    python tail_fill.py --since 2026-09-15

The archives lag about two days, so the most recent day or two never appears in
the store. `update_tail` in the kline module fetches the last 1,500 bars, which
is only ~25 hours and leaves a hole when the gap is wider. This pages from an
explicit start instead, so the join is exact rather than nearly.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

import aiohttp
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from vss import klines                                         # noqa: E402


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2026-09-15")
    ap.add_argument("--market", default="um")
    ap.add_argument("--concurrency", type=int, default=8)
    ap.add_argument("--only-missing", action="store_true")
    ap.add_argument("--pause", type=float, default=0.0)
    a = ap.parse_args()

    t0 = int(pd.Timestamp(a.since, tz="UTC").timestamp()*1000)
    syms = klines.stored_symbols(a.market)
    if a.only_missing:
        need = []
        for s_ in syms:
            d = klines.load(a.market, s_)
            if d.empty or int(d["ts"].iloc[-1]) < t0 + 86_000_000:
                need.append(s_)
        syms = need
        print(f"{len(syms)} symbols still short of {a.since}")
    sem = asyncio.Semaphore(a.concurrency)
    done = {"n": 0, "bars": 0, "fail": 0, "err": ""}

    async with aiohttp.ClientSession() as sess:
        async def one(sym):
            async with sem:
                start, got = t0, []
                for _ in range(4):          # 4 x 1500 bars covers four days
                    try:
                        df = await klines.fetch_rest_klines(
                            sess, a.market, sym, limit=1500, start_ms=start)
                    except Exception as e:                     # noqa: BLE001
                        done["fail"] += 1
                        done["err"] = str(e)[:120]
                        return
                    if df.empty:
                        break
                    got.append(df)
                    last = int(df["ts"].iloc[-1])
                    if len(df) < 1500:
                        break
                    start = last + 60_000
                    if a.pause:
                        await asyncio.sleep(a.pause)
                if got:
                    all_ = pd.concat(got).drop_duplicates("ts").sort_values("ts")
                    klines._merge_to_store(a.market, sym, all_)
                    done["bars"] += len(all_)
            done["n"] += 1
            if done["n"] % 120 == 0:
                print(f"  {done['n']}/{len(syms)} symbols, "
                      f"{done['bars']:,} bars", flush=True)
        await asyncio.gather(*(one(s) for s in syms))

    print(f"{done['n']} symbols, {done['bars']:,} bars merged, "
          f"{done['fail']} failed   {done['err']}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
