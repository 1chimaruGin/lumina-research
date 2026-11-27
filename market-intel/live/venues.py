"""
Bybit, OKX, Aster and Hyperliquid as full exchanges: symbol lists, live 1-minute
candles into each exchange's bar store, REST catch-up, and the cross-exchange
columns computed from ANY exchange's point of view.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import sys
import time
from pathlib import Path

import aiohttp
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from cross_venue import onset, venue_view                       # noqa: E402

from .common import DAY_MS, MIN, _db_lock, now_ms               # noqa: E402

log = logging.getLogger("live.venues")
UA = {"User-Agent": "Mozilla/5.0 market-intel-live/1.0"}
OTHERS = ["bybit", "okx", "aster", "hyperliquid"]
ALL = ["binance"] + OTHERS
MULT = re.compile(r"^(10{3,})(?=[A-Z])")
# tokenized stocks, ETFs, commodities and forex: they move on a different clock
# from crypto and rarely run, so they are kept out of the universe entirely
BYBIT_SKIP = {"stock", "ETF", "commodity", "forex"}
ASTER_SKIP = {"STOCK", "ETF", "COMMODITIES"}
OKX_SKIP = {"3", "4"}                      # 3 = equities, 4 = commodities
HL_SKIP = {"SPX"}


def coin(base: str) -> str:
    return MULT.sub("", base.upper())


def binance_coin(sym: str) -> str:
    return coin(sym[:-4] if sym.endswith("USDT") else sym)


def hl_coin(name: str) -> str:
    return coin(name[1:]) if name.startswith("k") and name[1:2].isupper() else coin(name)


class Venues:
    def __init__(self, engine, excluded: set[str]):
        self.e = engine
        self.excluded = excluded
        self.ids: dict[str, dict[str, str]] = {v: {} for v in ALL}      # venue -> coin -> id
        self.status = engine.status
        self.aster = None

    def coin_of(self, venue):
        return {i: c for c, i in self.ids[venue].items()}

    # ------------------------------------------------------------ listings --
    async def load_listings(self, binance_symbols):
        self.ids["binance"] = {binance_coin(x): x for x in binance_symbols}
        for venue, fn in (("bybit", self._list_bybit), ("okx", self._list_okx),
                          ("hyperliquid", self._list_hl), ("aster", self._list_aster)):
            for attempt in range(1, 7):
                try:
                    async with aiohttp.ClientSession(
                            headers=UA, connector=aiohttp.TCPConnector(force_close=True)) as s:
                        await fn(s)
                    break
                except Exception as e:                          # noqa: BLE001
                    log.warning("listing %s attempt %d failed: %s", venue, attempt, e)
                    await asyncio.sleep(3*attempt)
        log.info("listings: %s", {v: len(m) for v, m in self.ids.items()})

    def _keep(self, venue, c, vid):
        if c not in self.excluded:
            self.ids[venue][c] = vid

    async def _list_bybit(self, s):
        async with s.get("https://api.bybit.com/v5/market/instruments-info",
                         params={"category": "linear", "limit": 1000}) as r:
            for x in (await r.json())["result"]["list"]:
                if (x["quoteCoin"] == "USDT" and x["status"] == "Trading"
                        and x["contractType"] == "LinearPerpetual"
                        and x.get("symbolType") not in BYBIT_SKIP):
                    self._keep("bybit", coin(x["baseCoin"]), x["symbol"])

    async def _list_okx(self, s):
        async with s.get("https://www.okx.com/api/v5/public/instruments", params={"instType": "SWAP"}) as r:
            for x in (await r.json())["data"]:
                if (x["settleCcy"] == "USDT" and x["state"] == "live"
                        and x.get("instCategory") not in OKX_SKIP):
                    self._keep("okx", coin(x["instId"].split("-")[0]), x["instId"])

    async def _list_hl(self, s):
        async with s.post("https://api.hyperliquid.xyz/info", json={"type": "meta"}) as r:
            for u in (await r.json())["universe"]:
                if not u.get("isDelisted") and u["name"] not in HL_SKIP:
                    self._keep("hyperliquid", hl_coin(u["name"]), u["name"])

    async def _list_aster(self, s):
        import ccxt
        self.aster = ccxt.aster({"timeout": 20000, "enableRateLimit": True})
        info = await asyncio.get_running_loop().run_in_executor(None, self.aster.fapiPublicGetV1ExchangeInfo)
        for x in info["symbols"]:
            sub = {str(v).upper() for v in (x.get("underlyingSubType") or [])}
            if (x.get("contractType") == "PERPETUAL" and x.get("status") == "TRADING"
                    and x.get("quoteAsset") == "USDT" and not (sub & ASTER_SKIP)):
                self._keep("aster", coin(x["baseAsset"]), x["symbol"])

    def put(self, venue, vid, row):
        det = self.e.detectors.get(venue)
        if det is not None:
            det.bars.add(vid, row)
        self.status[f"venue_{venue}"] = {"last": time.time()}

    # ------------------------------------------------------------ streams --
    async def _ws(self, name, url, subs, handle, ping=None, every=20):
        backoff = 1
        while True:
            try:
                async with aiohttp.ClientSession(headers=UA) as s:
                    async with s.ws_connect(url, heartbeat=None, max_msg_size=0) as ws:
                        for m in subs:
                            await ws.send_str(json.dumps(m))
                            await asyncio.sleep(0.12)
                        log.info("%s connected (%d subscribe messages)", name, len(subs))
                        backoff, last = 1, time.time()
                        while True:
                            try:
                                msg = await asyncio.wait_for(ws.receive(), timeout=every)
                            except asyncio.TimeoutError:
                                msg = None
                            if ping and time.time() - last >= every:
                                await ws.send_str(ping if isinstance(ping, str) else json.dumps(ping))
                                last = time.time()
                            if msg is None:
                                continue
                            if msg.type != aiohttp.WSMsgType.TEXT:
                                if msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                                    break
                                continue
                            if msg.data == "pong":
                                continue
                            handle(json.loads(msg.data))
            except Exception as e:                              # noqa: BLE001
                log.warning("%s dropped: %s", name, e)
            await asyncio.sleep(backoff + random.random())
            backoff = min(backoff*2, 60)

    def streams(self):
        tasks = []

        def h_by(d):
            t = d.get("topic", "")
            if t.startswith("kline.1."):
                for k in d.get("data", []):
                    if k.get("confirm"):
                        self.put("bybit", t[8:], (int(k["start"]), float(k["open"]), float(k["high"]),
                                                  float(k["low"]), float(k["close"]), float(k["volume"]),
                                                  float(k["turnover"])))
        tops = [f"kline.1.{x}" for x in self.ids["bybit"].values()]
        for i in range(0, len(tops), 150):
            chunk = tops[i:i+150]
            tasks.append(self._ws(f"bybit ws {i//150}", "wss://stream.bybit.com/v5/public/linear",
                                  [{"op": "subscribe", "args": chunk[j:j+10]} for j in range(0, len(chunk), 10)],
                                  h_by, ping={"op": "ping"}, every=20))

        def h_ok(d):
            arg = d.get("arg", {})
            if arg.get("channel") == "candle1m":
                for k in d.get("data", []):
                    if k[8] == "1":
                        self.put("okx", arg["instId"], (int(k[0]), float(k[1]), float(k[2]), float(k[3]),
                                                        float(k[4]), float(k[6]), float(k[7])))
        ids = list(self.ids["okx"].values())
        for i in range(0, len(ids), 200):
            chunk = ids[i:i+200]
            tasks.append(self._ws(f"okx ws {i//200}", "wss://ws.okx.com:8443/ws/v5/business",
                                  [{"op": "subscribe", "args": [{"channel": "candle1m", "instId": x} for x in chunk[j:j+40]]}
                                   for j in range(0, len(chunk), 40)], h_ok, ping="ping", every=25))

        up = {v.lower(): v for v in self.ids["aster"].values()}

        def h_as(d):
            k = d.get("data", {}).get("k")
            if k and k.get("x"):
                vid = up.get(k["s"].lower())
                if vid:
                    self.put("aster", vid, (int(k["t"]), float(k["o"]), float(k["h"]), float(k["l"]),
                                            float(k["c"]), float(k["v"]), float(k["q"])))
        syms = list(up)
        for i in range(0, len(syms), 150):
            url = "wss://fstream.asterdex.com/stream?streams=" + "/".join(f"{x}@kline_1m" for x in syms[i:i+150])
            tasks.append(self._ws(f"aster ws {i//150}", url, [], h_as, every=30))

        def h_hl(d):
            if d.get("channel") == "candle":
                k = d["data"]
                v = float(k["v"])
                self.put("hyperliquid", k["s"], (int(k["t"]), float(k["o"]), float(k["h"]), float(k["l"]),
                                                 float(k["c"]), v, v*float(k["c"])))
        hl = list(self.ids["hyperliquid"].values())
        tasks.append(self._ws("hyperliquid ws", "wss://api.hyperliquid.xyz/ws",
                              [{"method": "subscribe", "subscription": {"type": "candle", "coin": x, "interval": "1m"}}
                               for x in hl], h_hl, ping={"method": "ping"}, every=40))
        return tasks

    # ------------------------------------------------------------ REST catch-up --
    async def rest_range(self, s, venue, vid, a, b):
        """1-minute rows (ts, o, h, l, c, v, quote) with a <= ts <= b, paged."""
        out = []
        if venue == "bybit":
            cur = a
            while cur <= b:
                e = min(cur + 999*MIN, b)
                async with s.get("https://api.bybit.com/v5/market/kline",
                                 params={"category": "linear", "symbol": vid, "interval": "1",
                                         "start": cur, "end": e, "limit": 1000}) as r:
                    L = (await r.json())["result"]["list"]
                out += [(int(k[0]), *map(float, k[1:7])) for k in L]
                cur = e + MIN
                await asyncio.sleep(0.12)
        elif venue == "okx":
            cur = b + MIN
            while True:
                async with s.get("https://www.okx.com/api/v5/market/history-candles",
                                 params={"instId": vid, "bar": "1m", "after": cur, "limit": 300}) as r:
                    L = (await r.json()).get("data") or []
                if not L:
                    break
                out += [(int(k[0]), float(k[1]), float(k[2]), float(k[3]), float(k[4]),
                         float(k[6]), float(k[7])) for k in L if k[8] == "1"]
                oldest = int(L[-1][0])
                await asyncio.sleep(0.12)
                if oldest <= a:
                    break
                cur = oldest
        elif venue == "aster":
            cur = a
            while cur <= b:
                L = await asyncio.get_running_loop().run_in_executor(
                    None, lambda c=cur: self.aster.fapiPublicGetV1Klines(
                        {"symbol": vid, "interval": "1m", "startTime": c, "endTime": b, "limit": 1000}))
                if not L:
                    break
                out += [(int(k[0]), float(k[1]), float(k[2]), float(k[3]), float(k[4]),
                         float(k[5]), float(k[7])) for k in L]
                if len(L) < 1000:
                    break
                cur = int(L[-1][0]) + MIN
        else:
            async with s.post("https://api.hyperliquid.xyz/info",
                              json={"type": "candleSnapshot", "req": {"coin": vid, "interval": "1m",
                                                                     "startTime": a, "endTime": b}}) as r:
                L = await r.json()
            out += [(int(k["t"]), float(k["o"]), float(k["h"]), float(k["l"]), float(k["c"]),
                     float(k["v"]), float(k["v"])*float(k["c"])) for k in L]
            await asyncio.sleep(0.25)
        return [x for x in out if a <= x[0] <= b]

    async def gap_fill(self, venue):
        det = self.e.detectors[venue]
        end = now_ms()//MIN*MIN - MIN
        conn = aiohttp.TCPConnector(force_close=True, limit=4)
        async with aiohttp.ClientSession(headers=UA, connector=conn) as s:
            for k, vid in enumerate(det.symbols, 1):
                s_end = det.bars.store_bounds(vid)[1]
                a = (s_end + MIN) if s_end else end - (5000*MIN if venue == "hyperliquid" else 8*DAY_MS)
                if a > end:
                    continue
                for attempt in (1, 2, 3):
                    try:
                        for r in await self.rest_range(s, venue, vid, a, end):
                            det.bars.add(vid, r)
                        break
                    except Exception as e:                      # noqa: BLE001
                        if attempt == 3:
                            log.warning("gap fill %s %s failed: %s", venue, vid, e)
                        await asyncio.sleep(2*attempt)
                if k % 50 == 0:
                    self.status[f"gap_fill_{venue}"] = f"{k}/{len(det.symbols)}"
        n = await asyncio.get_running_loop().run_in_executor(None, det.bars.flush, end - 3*60*MIN)
        self.status[f"gap_fill_{venue}"] = "done"
        log.info("%s gap fill done, %d symbols written to the store", venue, n)

    # ------------------------------------------------------------ columns --
    def columns(self, base, vid, ts) -> dict:
        """Cross-exchange view of one spike, from `base` exchange's point of view."""
        c = self.coin_of(base).get(vid, vid)
        frames, listed, unavailable = {}, [], []
        for v in ALL:
            i = self.ids[v].get(c)
            if not i:
                continue
            if v != base:
                listed.append(v)
            d = self.e.detectors[v].bars.get(i, ts - 45*MIN, ts + 6*MIN) if v in self.e.detectors else None
            if d is None or d.empty or ts - 11*MIN not in set(d.ts.astype(np.int64)):
                if v != base:
                    unavailable.append(v)
                continue
            frames[v] = d[["ts", "open", "high", "low", "close", "volume", "quote_volume"]]
        views = {v: venue_view(f, ts, v) for v, f in frames.items()}
        views = {v: x for v, x in views.items() if x}
        bf = frames.get(base)
        move = None
        if bf is not None:
            w = bf[(bf.ts == ts - 11*MIN) | (bf.ts == ts)]
            if len(w) == 2 and w.close.iloc[0] > 0:
                move = float(w.close.iloc[-1]/w.close.iloc[0] - 1)
        ons = {v: onset(f, ts, move, ts - 11*MIN) for v, f in frames.items()}
        got = {v: o for v, o in ons.items() if o is not None}
        leader, lead_min = None, 0
        if got and move and abs(move) >= 0.01:
            earliest = min(got.values())
            first = sorted(v for v, o in got.items() if o == earliest)
            bo = got.get(base)
            if bo == earliest:
                leader = "same minute" if len(first) > 1 else base
            else:
                leader = first[0] if len(first) == 1 else "+".join(first)
                lead_min = int((bo - earliest)//MIN) if bo is not None else 0
        elif move is not None and abs(move) < 0.01:
            leader = "no clear move"
        tot = sum(x["qv"] for x in views.values())
        return {"base": base, "listed": listed, "unavailable": unavailable,
                "spiked_on": [v for v, x in views.items() if v != base and x["spiked"]],
                "reacted_on": [v for v, x in views.items() if v != base and x["reacted"]],
                "leader": leader, "lead_min": lead_min,
                "share": (views[base]["qv"]/tot) if base in views and tot > 0 else None,
                "move": move}

    async def fill_loop(self):
        while True:
            try:
                with _db_lock:
                    rows = self.e.db.execute(
                        "select venue, symbol, ts from spikes where xv is null and ts <= ? order by ts desc",
                        (now_ms() - 6*MIN,)).fetchall()
                for venue, vid, ts in rows:
                    if venue not in self.e.detectors or not all(
                            self.status.get(f"gap_fill_{v}") == "done" for v in ALL if v in self.e.detectors):
                        continue
                    xv = await asyncio.get_running_loop().run_in_executor(None, self.columns, venue, vid, ts)
                    with _db_lock:
                        self.e.db.execute("update spikes set xv=? where venue=? and symbol=? and ts=?",
                                          (json.dumps(xv), venue, vid, ts))
                        self.e.db.commit()
            except Exception:                                   # noqa: BLE001
                log.exception("cross-exchange fill failed")
            await asyncio.sleep(20)
