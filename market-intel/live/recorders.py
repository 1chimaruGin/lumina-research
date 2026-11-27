"""
Research data that can only be captured live, saved under data/live_research/.

  books/        order book top 20, every minute, from 10 min before to 60 min after
                each spike (Binance kept continuously in memory, so the 10 minutes
                BEFORE are real; other exchanges from the moment of detection)
  liquidations/ every forced liquidation on Binance, Bybit, OKX and Aster
  snapshots/    once a minute, every coin: mark, index, funding, open interest
                (Binance OI per spike coin only -- it costs a request per coin)
  trades/       every trade on Bybit, OKX, Aster and Hyperliquid for 60 min after
                each spike (Binance trades are in Binance's own free archive)

Files are written in 10-minute parts: <kind>/<YYYY-MM-DD>/<venue>_<HHMM>.parquet
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from collections import deque
from pathlib import Path

import aiohttp
import pandas as pd

from .common import MIN, now_ms
from .venues import UA, binance_coin

log = logging.getLogger("live.research")
ROOT = Path(__file__).resolve().parent.parent / "data" / "live_research"
WATCH_MIN = 60
RING = 11


class Sink:
    """Buffered rows per (kind, venue), flushed to parquet parts every 10 minutes."""

    def __init__(self, status):
        self.rows: dict[tuple, list] = {}
        self.status = status
        self.counts: dict[str, int] = {}

    def add(self, kind, venue, row):
        self.rows.setdefault((kind, venue), []).append(row)
        self.counts[kind] = self.counts.get(kind, 0) + 1

    def flush(self):
        rows, self.rows = self.rows, {}
        stamp = pd.Timestamp(now_ms(), unit="ms")
        for (kind, venue), rs in rows.items():
            if not rs:
                continue
            d = ROOT / kind / stamp.strftime("%Y-%m-%d")
            d.mkdir(parents=True, exist_ok=True)
            df = pd.DataFrame(rs)
            for c in df.columns:
                if df[c].map(lambda x: isinstance(x, (list, dict))).any():
                    df[c] = df[c].map(json.dumps)
            p = d / f"{venue}_{stamp.strftime('%H%M%S')}.parquet"
            df.to_parquet(p, index=False)
        self.status["research"] = {"rows_written": dict(self.counts), "last_flush": time.time()}


class Research:
    def __init__(self, engine, venues):
        self.engine, self.venues = engine, venues
        self.sink = Sink(engine.status)
        self.book: dict[str, dict] = {}                       # binance symbol -> latest book
        self.ring: dict[str, deque] = {}                      # binance symbol -> per-minute books
        self.mark: dict[str, dict] = {}                       # binance symbol -> latest markPrice
        self.watch: dict[tuple, int] = {}                     # (symbol, spike ts) -> until
        self.trade_subs: dict[str, dict] = {v: {} for v in ("bybit", "okx", "aster", "hyperliquid")}
        self.trade_ws: dict[str, aiohttp.ClientWebSocketResponse] = {}

    # ------------------------------------------------------------ generic ws --
    async def _ws(self, name, url, handle, subs=(), ping=None, every=20, keep=None):
        backoff = 1
        while True:
            try:
                async with aiohttp.ClientSession(headers=UA) as s:
                    async with s.ws_connect(url, heartbeat=None, max_msg_size=0) as ws:
                        if keep:
                            self.trade_ws[keep] = ws
                        for m in subs:
                            await ws.send_str(json.dumps(m))
                            await asyncio.sleep(0.12)
                        if keep:
                            await self._resubscribe(keep)
                        log.info("research %s connected", name)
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
                log.warning("research %s dropped: %s", name, e)
            if keep:
                self.trade_ws.pop(keep, None)
            await asyncio.sleep(backoff + random.random())
            backoff = min(backoff*2, 60)

    # ------------------------------------------------------------ continuous --
    def tasks(self):
        t = []
        syms = [x.lower() for x in self.engine.symbols]

        def h_book(d):
            x = d.get("data", {})
            if x.get("e") == "depthUpdate":
                self.book[x["s"]] = {"ts": x["E"], "bids": x["b"], "asks": x["a"]}
        for i in range(0, len(syms), 150):
            url = ("wss://fstream.binance.com/public/stream?streams="
                   + "/".join(f"{s}@depth20@500ms" for s in syms[i:i+150]))
            t.append(self._ws(f"binance book {i//150}", url, h_book, every=30))

        def h_mark(d):
            for x in d.get("data", []):
                self.mark[x["s"]] = x
        t.append(self._ws("binance mark", "wss://fstream.binance.com/market/stream?streams=!markPrice@arr@1s",
                          h_mark, every=30))

        def liq(venue):
            def h(d):
                if venue in ("binance", "aster"):
                    o = d.get("data", {}).get("o")
                    if o:
                        self.sink.add("liquidations", venue, {"ts": int(o["T"]), "symbol": o["s"], "side": o["S"],
                                                              "price": float(o["ap"] or o["p"]), "qty": float(o["z"] or o["q"]),
                                                              "status": o["X"]})
                elif venue == "okx":
                    for x in d.get("data", []):
                        for k in x.get("details", []):
                            self.sink.add("liquidations", venue, {"ts": int(k["ts"]), "symbol": x["instId"],
                                                                  "side": k["side"], "price": float(k["bkPx"]),
                                                                  "qty": float(k["sz"]), "status": k.get("posSide")})
                elif venue == "bybit":
                    if str(d.get("topic", "")).startswith("allLiquidation"):
                        for k in d.get("data", []):
                            self.sink.add("liquidations", venue, {"ts": int(k["T"]), "symbol": k["s"], "side": k["S"],
                                                                  "price": float(k["p"]), "qty": float(k["v"]), "status": None})
            return h
        t.append(self._ws("binance liquidations", "wss://fstream.binance.com/market/stream?streams=!forceOrder@arr",
                          liq("binance"), every=30))
        t.append(self._ws("aster liquidations", "wss://fstream.asterdex.com/stream?streams=!forceOrder@arr",
                          liq("aster"), every=30))
        t.append(self._ws("okx liquidations", "wss://ws.okx.com:8443/ws/v5/public", liq("okx"),
                          subs=[{"op": "subscribe", "args": [{"channel": "liquidation-orders", "instType": "SWAP"}]}],
                          ping="ping", every=25))
        by = [f"allLiquidation.{v}" for v in self.venues.ids["bybit"].values()]
        for i in range(0, len(by), 150):
            chunk = by[i:i+150]
            t.append(self._ws(f"bybit liquidations {i//150}", "wss://stream.bybit.com/v5/public/linear",
                              liq("bybit"), subs=[{"op": "subscribe", "args": chunk[j:j+10]}
                                                  for j in range(0, len(chunk), 10)],
                              ping={"op": "ping"}, every=20))
        # trade connections, subscribed per spike
        t.append(self._ws("bybit trades", "wss://stream.bybit.com/v5/public/linear", self._trade("bybit"),
                          ping={"op": "ping"}, every=20, keep="bybit"))
        t.append(self._ws("okx trades", "wss://ws.okx.com:8443/ws/v5/public", self._trade("okx"),
                          ping="ping", every=25, keep="okx"))
        t.append(self._ws("hyperliquid trades", "wss://api.hyperliquid.xyz/ws", self._trade("hyperliquid"),
                          ping={"method": "ping"}, every=40, keep="hyperliquid"))
        t.append(self._ws("aster trades", "wss://fstream.asterdex.com/ws", self._trade("aster"),
                          every=30, keep="aster"))
        t.append(self.minute_loop())
        t.append(self.flush_loop())
        return t

    # ------------------------------------------------------------ trades --
    def _trade(self, venue):
        def h(d):
            if venue == "bybit" and str(d.get("topic", "")).startswith("publicTrade."):
                for k in d.get("data", []):
                    self.sink.add("trades", venue, {"ts": int(k["T"]), "symbol": k["s"], "side": k["S"],
                                                    "price": float(k["p"]), "qty": float(k["v"])})
            elif venue == "okx" and d.get("arg", {}).get("channel") == "trades":
                for k in d.get("data", []):
                    self.sink.add("trades", venue, {"ts": int(k["ts"]), "symbol": k["instId"], "side": k["side"],
                                                    "price": float(k["px"]), "qty": float(k["sz"])})
            elif venue == "hyperliquid" and d.get("channel") == "trades":
                for k in d.get("data", []):
                    # `users` carries BOTH counterparty addresses on every fill,
                    # which no centralised exchange exposes. It was being thrown
                    # away here. Identity is the one kind of data this project
                    # has never had, and it cannot be recovered later -- a trade
                    # not recorded today is gone. `tid` dedups, `hash` links to
                    # the chain. The sink builds its frame from dict keys, so
                    # extra fields need no schema change and old files stay
                    # readable.
                    u = k.get("users") or []
                    self.sink.add("trades", venue, {"ts": int(k["time"]), "symbol": k["coin"],
                                                    "side": "buy" if k["side"] == "B" else "sell",
                                                    "price": float(k["px"]), "qty": float(k["sz"]),
                                                    "buyer": (u[0] if len(u) > 0 else None),
                                                    "seller": (u[1] if len(u) > 1 else None),
                                                    "tid": k.get("tid"), "hash": k.get("hash")})
            elif venue == "aster" and d.get("e") == "aggTrade":
                self.sink.add("trades", venue, {"ts": int(d["T"]), "symbol": d["s"],
                                                "side": "sell" if d["m"] else "buy",
                                                "price": float(d["p"]), "qty": float(d["q"])})
        return h

    def _sub_msg(self, venue, vid, on=True):
        if venue == "bybit":
            return {"op": "subscribe" if on else "unsubscribe", "args": [f"publicTrade.{vid}"]}
        if venue == "okx":
            return {"op": "subscribe" if on else "unsubscribe", "args": [{"channel": "trades", "instId": vid}]}
        if venue == "hyperliquid":
            return {"method": "subscribe" if on else "unsubscribe", "subscription": {"type": "trades", "coin": vid}}
        return {"method": "SUBSCRIBE" if on else "UNSUBSCRIBE", "params": [f"{vid.lower()}@aggTrade"], "id": int(time.time())}

    async def _resubscribe(self, venue):
        ws = self.trade_ws.get(venue)
        for vid in list(self.trade_subs[venue]):
            if ws:
                await ws.send_str(json.dumps(self._sub_msg(venue, vid)))

    async def _set_trades(self, venue, vid, until):
        subs = self.trade_subs[venue]
        new = vid not in subs
        subs[vid] = max(until, subs.get(vid, 0))
        ws = self.trade_ws.get(venue)
        if new and ws:
            try:
                await ws.send_str(json.dumps(self._sub_msg(venue, vid)))
            except Exception as e:                              # noqa: BLE001
                log.warning("trade subscribe %s %s: %s", venue, vid, e)

    # ------------------------------------------------------------ spikes --
    async def on_spike(self, venue, sym, ts):
        """Called for each LIVE spike: dump the pre-spike books and start watching.
        Research follows Binance spikes (its books are held continuously), and
        since 2026-10-17 hyperliquid's own spikes too -- see below."""
        if venue == "hyperliquid":
            # Hyperliquid is the only venue with positive measured EV and the
            # one where the pooled model is weakest, because three order-flow
            # features (featurize.py:105) arrive blank there. Its trade feed is
            # the only source that could fill them, and it carries both
            # counterparty wallets on every fill, which nothing else offers.
            # But trades were subscribed only when a BINANCE spike fired, so a
            # week of capture matched 7 of 288 hyperliquid spikes. Following
            # its own spikes is what makes that research possible at all.
            # Books are not dumped: only binance's are held in the ring.
            until = ts + WATCH_MIN*MIN
            await self._set_trades("hyperliquid", sym, until)
            log.info("research watching hyperliquid %s for %d min", sym, WATCH_MIN)
            return
        if venue != "binance":
            return
        until = ts + WATCH_MIN*MIN
        self.watch[(sym, ts)] = until
        for snap in list(self.ring.get(sym, [])):
            self.sink.add("books", "binance", {"spike_ts": ts, "symbol": sym, **snap})
        c = binance_coin(sym)
        for v in ("bybit", "okx", "aster", "hyperliquid"):
            vid = self.venues.ids[v].get(c)
            if vid:
                await self._set_trades(v, vid, until)
        log.info("research watching %s for %d min", sym, WATCH_MIN)

    async def minute_loop(self):
        # force_close: these polls run once a minute, and exchanges drop idle
        # keep-alive connections before then -- reusing one gave "connection reset
        # by peer" on most minutes
        conn = aiohttp.TCPConnector(force_close=True, limit=20)
        async with aiohttp.ClientSession(headers=UA, connector=conn) as s:
            while True:
                nxt = (now_ms()//MIN + 1)*MIN + 1_500
                await asyncio.sleep(max(0.5, (nxt - now_ms())/1000))
                T = now_ms()//MIN*MIN
                try:
                    await self._minute(s, T)
                except Exception:                               # noqa: BLE001
                    log.exception("research minute failed")

    async def _minute(self, s, T):
        # rings of Binance books, one snapshot a minute per symbol
        for sym, b in self.book.items():
            self.ring.setdefault(sym, deque(maxlen=RING)).append(
                {"ts": T, "book_ts": b["ts"], "bids": b["bids"], "asks": b["asks"]})
        live = {k: u for k, u in self.watch.items() if u >= T}
        # a COPY: on_spike adds to self.watch during the awaits below, and iterating the
        # same dict raised "dictionary changed size during iteration" 47 times in a week,
        # dropping that minute's books/OI/snapshots each time
        self.watch = dict(live)
        watched = {sym for sym, _ in live}
        # Binance: books + OI for watched symbols
        for (sym, ts) in live:
            b = self.book.get(sym)
            if b:
                self.sink.add("books", "binance", {"spike_ts": ts, "symbol": sym, "ts": T,
                                                   "book_ts": b["ts"], "bids": b["bids"], "asks": b["asks"]})
        for sym in watched:
            try:
                async with s.get("https://fapi.binance.com/fapi/v1/openInterest", params={"symbol": sym},
                                 timeout=aiohttp.ClientTimeout(total=10)) as r:
                    if r.status == 200:
                        j = await r.json()
                        self.sink.add("snapshots", "binance_oi", {"ts": T, "symbol": sym,
                                                                  "open_interest": float(j["openInterest"])})
                await asyncio.sleep(0.2)
            except Exception as e:                              # noqa: BLE001
                log.warning("binance OI %s: %s", sym, e)
        # Binance mark/index/funding for every symbol, from the stream
        for sym, x in self.mark.items():
            self.sink.add("snapshots", "binance", {"ts": T, "symbol": sym, "mark": float(x["p"]),
                                                   "index": float(x["i"]), "funding": float(x["r"]),
                                                   "next_funding": int(x["T"])})
        # other exchanges: one request each for every coin; each on its own, retried
        # once, so one exchange failing cannot skip the others
        for venue, fn in (("bybit", self._snap_bybit), ("okx", self._snap_okx),
                          ("hyperliquid", self._snap_hl), ("aster", self._snap_aster)):
            for attempt in (1, 2):
                try:
                    await fn(s, T)
                    break
                except Exception as e:                          # noqa: BLE001
                    if attempt == 2:
                        log.warning("snapshot %s failed twice: %s", venue, e)
                    await asyncio.sleep(1)
        # other exchanges' books for watched coins
        for (sym, ts) in live:
            c = binance_coin(sym)
            for v in ("bybit", "okx", "hyperliquid", "aster"):
                vid = self.venues.ids[v].get(c)
                if not vid:
                    continue
                try:
                    bk = await self._book(s, v, vid)
                    if bk:
                        self.sink.add("books", v, {"spike_ts": ts, "symbol": vid, "ts": T, **bk})
                except Exception as e:                          # noqa: BLE001
                    log.warning("book %s %s: %s", v, vid, e)
        # end trade subscriptions whose spikes are over
        for v, subs in self.trade_subs.items():
            for vid, until in list(subs.items()):
                if until < T:
                    subs.pop(vid, None)
                    ws = self.trade_ws.get(v)
                    if ws:
                        try:
                            await ws.send_str(json.dumps(self._sub_msg(v, vid, on=False)))
                        except Exception:                       # noqa: BLE001
                            pass

    async def _snap_bybit(self, s, T):
        async with s.get("https://api.bybit.com/v5/market/tickers", params={"category": "linear"}) as r:
            rows = (await r.json())["result"]["list"]
        for x in rows:
            self.sink.add("snapshots", "bybit", {"ts": T, "symbol": x["symbol"],
                "mark": _f(x.get("markPrice")), "index": _f(x.get("indexPrice")),
                "funding": _f(x.get("fundingRate")), "open_interest_usd": _f(x.get("openInterestValue")),
                "volume_24h_usd": _f(x.get("turnover24h"))})

    async def _snap_okx(self, s, T):
        async with s.get("https://www.okx.com/api/v5/public/open-interest", params={"instType": "SWAP"}) as r:
            rows = (await r.json())["data"]
        for x in rows:
            self.sink.add("snapshots", "okx", {"ts": T, "symbol": x["instId"],
                "open_interest_usd": _f(x.get("oiUsd")), "open_interest": _f(x.get("oiCcy"))})

    async def _snap_hl(self, s, T):
        async with s.post("https://api.hyperliquid.xyz/info", json={"type": "metaAndAssetCtxs"}) as r:
            meta, ctxs = await r.json()
        for u, x in zip(meta["universe"], ctxs):
            self.sink.add("snapshots", "hyperliquid", {"ts": T, "symbol": u["name"],
                "mark": _f(x.get("markPx")), "index": _f(x.get("oraclePx")),
                "funding": _f(x.get("funding")), "open_interest": _f(x.get("openInterest")),
                "volume_24h_usd": _f(x.get("dayNtlVlm"))})

    async def _snap_aster(self, s, T):
        if self.venues.aster is None:
            return
        prem = await asyncio.get_running_loop().run_in_executor(
            None, self.venues.aster.fapiPublicGetV1PremiumIndex)
        for x in prem:
            self.sink.add("snapshots", "aster", {"ts": T, "symbol": x["symbol"],
                "mark": _f(x.get("markPrice")), "index": _f(x.get("indexPrice")),
                "funding": _f(x.get("lastFundingRate"))})

    async def _book(self, s, v, vid):
        if v == "bybit":
            async with s.get("https://api.bybit.com/v5/market/orderbook",
                             params={"category": "linear", "symbol": vid, "limit": 50}) as r:
                j = (await r.json())["result"]
                return {"book_ts": int(j["ts"]), "bids": j["b"][:20], "asks": j["a"][:20]}
        if v == "okx":
            async with s.get("https://www.okx.com/api/v5/market/books", params={"instId": vid, "sz": 20}) as r:
                j = (await r.json())["data"][0]
                return {"book_ts": int(j["ts"]), "bids": [x[:2] for x in j["bids"]], "asks": [x[:2] for x in j["asks"]]}
        if v == "hyperliquid":
            async with s.post("https://api.hyperliquid.xyz/info", json={"type": "l2Book", "coin": vid}) as r:
                j = await r.json()
                bids, asks = j["levels"]
                return {"book_ts": int(j["time"]), "bids": [[x["px"], x["sz"]] for x in bids[:20]],
                        "asks": [[x["px"], x["sz"]] for x in asks[:20]]}
        j = await asyncio.get_running_loop().run_in_executor(
            None, lambda: self.venues.aster.fapiPublicGetV1Depth({"symbol": vid, "limit": 20}))
        return {"book_ts": int(j.get("T") or j.get("E") or now_ms()), "bids": j["bids"], "asks": j["asks"]}

    async def flush_loop(self):
        while True:
            await asyncio.sleep(600)
            try:
                await asyncio.get_running_loop().run_in_executor(None, self.sink.flush)
            except Exception:                                   # noqa: BLE001
                log.exception("research flush failed")


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None
