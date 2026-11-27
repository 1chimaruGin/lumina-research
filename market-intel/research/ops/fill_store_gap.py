#!/usr/bin/env python3
"""
Repair holes in the 1-minute kline store from the REST API.

    python fill_store_gap.py --from "2026-10-06 19:00" --to "2026-10-07 19:00"
    python fill_store_gap.py --scan            # just report holes, write nothing

Why this exists. `binance_flush` moves the live tail into the parquet store once
a day and DROPS those minutes from memory. If the app restarts before a flush,
whatever had not been written is gone from both places, and nothing notices --
the flush keeps logging success every day while the store silently stops
advancing. That is how the store came to be 48 hours behind on 2026-10-08 while
the log showed eight consecutive clean flushes.

The damage is not obvious either, because a 24h outcome window needs 1,440
contiguous minutes: a hole anywhere inside it truncates `max_gain`, and a
truncated peak looks exactly like a signal that failed. Four high-scoring rows
on Oct 7-8 read as flat when one of them had been observed for 24 minutes.

`klines.update_tail` does not fix this -- it tops up roughly the last day, so
after it ran the store jumped from Oct 6 19:28 straight to Oct 7 18:20 and left
a 1,372-minute hole in between.
"""

from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import argparse
import asyncio

import aiohttp
import numpy as np
import pandas as pd

from live.common import DAY_MS, MIN
from vss import klines

COLS = ["ts", "open", "high", "low", "close", "volume",
        "quote_volume", "trades", "taker_buy_quote"]
URL = "https://fapi.binance.com/fapi/v1/klines"


def holes(market: str, sym: str, a: int, b: int) -> list[tuple[int, int]]:
    """Missing stretches inside [a, b], as (start, end) in ms."""
    try:
        d = pd.read_parquet(klines.store_path(market, sym), columns=["ts"])
    except Exception:                                           # noqa: BLE001
        return [(a, b)]
    t = np.sort(d.ts.to_numpy())
    t = t[(t >= a) & (t <= b)]
    if not len(t):
        return [(a, b)]
    out = []
    if t[0] > a:
        out.append((a, int(t[0]) - MIN))
    g = np.flatnonzero(np.diff(t) > MIN)
    for i in g:
        out.append((int(t[i]) + MIN, int(t[i+1]) - MIN))
    if t[-1] < b:
        out.append((int(t[-1]) + MIN, b))
    return out


async def one(s: aiohttp.ClientSession, sym: str, a: int, b: int,
              sem: asyncio.Semaphore) -> int:
    rows = []
    cur = a
    while cur <= b:
        async with sem:
            for attempt in range(4):
                try:
                    async with s.get(URL, params={"symbol": sym, "interval": "1m",
                                                  "startTime": cur, "endTime": b,
                                                  "limit": 1000}, timeout=30) as r:
                        if r.status == 429:                     # rate limited
                            await asyncio.sleep(2*(attempt + 1))
                            continue
                        k = await r.json()
                    break
                except Exception:                               # noqa: BLE001
                    await asyncio.sleep(1 + attempt)
            else:
                return 0
        if not isinstance(k, list) or not k:
            break
        rows += [(int(x[0]), float(x[1]), float(x[2]), float(x[3]), float(x[4]),
                  float(x[5]), float(x[7]), float(x[8]), float(x[10])) for x in k]
        if len(k) < 1000:
            break
        cur = int(k[-1][0]) + MIN
    if not rows:
        return 0
    klines._merge_to_store("um", sym, pd.DataFrame(rows, columns=COLS))
    return len(rows)


async def run(syms: list[str], a: int, b: int, conc: int) -> None:
    sem = asyncio.Semaphore(conc)
    tot = 0
    async with aiohttp.ClientSession() as s:
        for i in range(0, len(syms), 40):
            batch = syms[i:i+40]
            got = await asyncio.gather(*[
                one(s, y, *h, sem) for y in batch for h in holes("um", y, a, b)])
            tot += sum(got)
            print(f"  {min(i+40, len(syms))}/{len(syms)} symbols, {tot} bars written",
                  flush=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="a", default=None)
    ap.add_argument("--to", dest="b", default=None)
    ap.add_argument("--scan", action="store_true")
    ap.add_argument("--concurrency", type=int, default=6)
    g = ap.parse_args()
    syms = klines.stored_symbols("um")
    if g.scan or not (g.a and g.b):
        # Scan ends at the DAILY FLUSH CUT (yesterday 00:00 UTC): bars after it are
        # still in the app's memory by design and would read as one hole per symbol.
        end = pd.Timestamp.utcnow().tz_localize(None)
        cut = (int(end.timestamp()*1000)//DAY_MS - 1)*DAY_MS
        a = int((end - pd.Timedelta(days=10)).timestamp()*1000)//MIN*MIN
        b = cut - MIN
        found = []
        for y in syms:
            for s_, e_ in holes("um", y, a, b):
                if e_ - s_ >= 5*MIN:
                    found.append((y, s_, e_))
        # group identical ranges: a feed outage shows as the same hole on many symbols
        by = {}
        for y, s_, e_ in found:
            by.setdefault((s_, e_), []).append(y)
        for (s_, e_), ys in sorted(by.items(), key=lambda kv: -len(kv[1]))[:15]:
            print(f"  {pd.Timestamp(s_, unit='ms')} -> {pd.Timestamp(e_, unit='ms')}  ({(e_-s_)//MIN} min)  {len(ys)} symbols"
                  + ("" if len(ys) > 3 else "  " + ", ".join(ys)))
        print(f"\n{len(found)} holes >=5min in the last 10 days up to the daily cut "
              f"({pd.Timestamp(cut, unit='ms')}), all {len(syms)} symbols, {len(by)} distinct ranges")
        return 0
    a = int(pd.Timestamp(g.a, tz="UTC").timestamp()*1000)//MIN*MIN
    b = int(pd.Timestamp(g.b, tz="UTC").timestamp()*1000)//MIN*MIN
    print(f"filling {pd.Timestamp(a, unit='ms')} -> {pd.Timestamp(b, unit='ms')} "
          f"across {len(syms)} symbols")
    asyncio.run(run(syms, a, b, g.concurrency))
    print("DONE")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
