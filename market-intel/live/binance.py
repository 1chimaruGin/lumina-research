"""Binance USDT-M: symbol universe, paced REST gap-fill, 1-minute kline streams."""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time

import aiohttp

log = logging.getLogger("live.binance")
UA = {"User-Agent": "Mozilla/5.0 market-intel-live/1.0"}
FAPI = "https://fapi.binance.com"
SPOT = "https://api.binance.com"
WS = "wss://fstream.binance.com/market/stream?streams="   # /ws/ no longer sends data
PER_CONN = 150
MIN = 60_000


class Pacer:
    """One request at a time, spaced out; long pause on 418/429 (IP ban warnings)."""

    def __init__(self, gap=0.25):
        self.gap, self.lock, self.last = gap, asyncio.Lock(), 0.0

    async def get(self, s, url, params=None):
        for attempt in range(6):
            async with self.lock:
                wait = self.last + self.gap - time.monotonic()
                if wait > 0:
                    await asyncio.sleep(wait)
                self.last = time.monotonic()
                try:
                    async with s.get(url, params=params,
                                     timeout=aiohttp.ClientTimeout(total=30)) as r:
                        if r.status in (418, 429):
                            pause = int(r.headers.get("Retry-After", "60")) + 5
                            log.warning("Binance %s on %s; pausing %ss", r.status, url, pause)
                            await asyncio.sleep(pause)
                            continue
                        r.raise_for_status()
                        return await r.json()
                except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                    log.warning("REST error %s (%s), retry %d", url, e, attempt + 1)
                    await asyncio.sleep(2*(attempt + 1))
        raise RuntimeError(f"REST failed: {url} {params}")


async def universe(s, pacer, excluded_bases: set[str]):
    fi = await pacer.get(s, FAPI + "/fapi/v1/exchangeInfo")
    si = await pacer.get(s, SPOT + "/api/v3/exchangeInfo", {"permissions": "SPOT"})
    spot = {x["symbol"] for x in si["symbols"] if x.get("status") == "TRADING"}

    def base_of(sym):
        b = sym[:-4] if sym.endswith("USDT") else sym
        return b[4:] if b.startswith("1000") else b

    perps = [x["symbol"] for x in fi["symbols"]
             if x.get("contractType") == "PERPETUAL" and x.get("quoteAsset") == "USDT"
             and x.get("status") == "TRADING"]
    keep = sorted(p for p in perps if base_of(p) not in excluded_bases)
    return keep, spot


async def klines_range(s, pacer, sym, a, b):
    """1-minute rows with open time in [a, b], paged."""
    out, cur = [], a
    while cur <= b:
        rows = await pacer.get(s, FAPI + "/fapi/v1/klines",
                               {"symbol": sym, "interval": "1m", "startTime": cur,
                                "endTime": b, "limit": 1000})
        if not rows:
            break
        for k in rows:
            out.append((int(k[0]), float(k[1]), float(k[2]), float(k[3]), float(k[4]),
                        float(k[5]), float(k[7]), float(k[8]), float(k[10])))
        nxt = int(rows[-1][0]) + MIN
        if nxt <= cur or len(rows) < 1000:
            break
        cur = nxt
    return out


async def stream_klines(symbols, on_bar, status: dict):
    """Closed 1-minute bars for every symbol, across several connections, forever."""
    chunks = [symbols[i:i+PER_CONN] for i in range(0, len(symbols), PER_CONN)]

    async def conn(k, chunk):
        url = WS + "/".join(f"{x.lower()}@kline_1m" for x in chunk)
        backoff = 1
        while True:
            try:
                async with aiohttp.ClientSession(headers=UA) as s:
                    async with s.ws_connect(url, heartbeat=30, max_msg_size=0) as ws:
                        log.info("binance ws %d connected (%d streams)", k, len(chunk))
                        status[f"binance_ws_{k}"] = {"up": True, "since": time.time()}
                        backoff = 1
                        async for msg in ws:
                            if msg.type != aiohttp.WSMsgType.TEXT:
                                if msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                                    break
                                continue
                            d = json.loads(msg.data).get("data", {})
                            kk = d.get("k")
                            status["binance_last_msg"] = time.time()
                            if kk and kk.get("x"):
                                await on_bar(kk["s"], (int(kk["t"]), float(kk["o"]), float(kk["h"]),
                                                       float(kk["l"]), float(kk["c"]), float(kk["v"]),
                                                       float(kk["q"]), float(kk["n"]), float(kk["Q"])))
            except Exception as e:                              # noqa: BLE001
                log.warning("binance ws %d dropped: %s", k, e)
            status[f"binance_ws_{k}"] = {"up": False, "since": time.time()}
            await asyncio.sleep(backoff + random.random())
            backoff = min(backoff*2, 60)

    await asyncio.gather(*(conn(k, c) for k, c in enumerate(chunks)))
