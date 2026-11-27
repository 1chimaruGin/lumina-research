"""
Derivatives recorder — captures the data Binance throws away.

Why this is urgent rather than nice-to-have: `/futures/data/openInterestHist`
has a hard 30-day cutoff (verified: a startTime 29 days back returns data, 35
days back returns `-1130 parameter 'startTime' is invalid`). Positioning ratios
are the same. Liquidations are never stored at all. So every day this is not
running is a day of positioning data that can never be recovered at any price.

Funding rate is the exception — `/fapi/v1/fundingRate` goes back to listing, so
it can be backfilled later and is not part of the urgent path.

Why positioning beats volume for this problem: a volume spike is *coincident* —
the volume already printed before you can act. Open interest plus funding tells
you who is trapped *before* price moves, which is the mechanism behind most
violent pumps on a perp (a squeeze is forced buying).

Rate-limit design
-----------------
  * `/fapi/*` shares a 2400 weight/minute IP budget. Every response carries
    `X-MBX-USED-WEIGHT-1M`; we read it and throttle on Binance's own number
    rather than our estimate, so we cannot drift out of sync.
  * `/futures/data/*` is a SEPARATE and much stricter IP bucket that does not
    report usage. It is polled on a slow, fixed schedule with a hard request
    spacing instead.
  * 429 backs off using Retry-After; 418 (IP ban) backs off hard and long.
  * Mark price and funding come from `/fapi/v1/premiumIndex`, which returns
    EVERY perp in a single weight-10 call, so the cost is flat no matter how
    many symbols are tracked.

Liquidations are the one thing with no REST path — `allForceOrders` was retired
and `forceOrders` is account-scoped — so they are websocket-only, and a
watchdog shouts if the stream is being silently dropped rather than letting the
gap pass unnoticed.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

import aiohttp
import websockets

from .config import DATA_DIR, endpoints

log = logging.getLogger("vss.recorder")

REC_DIR = DATA_DIR / "derivatives"

# /fapi/* weight budget. We stay well under so a burst never trips the limit.
WEIGHT_LIMIT = 2400
WEIGHT_SOFT = 1500          # start slowing down here
WEIGHT_HARD = 2000          # stop and wait for the minute to roll

# /futures/data/* is a separate IP bucket (~1000 req / 5 min, unreported).
FUTURES_DATA_MIN_SPACING = 0.35     # seconds between calls -> ~170/min ceiling


class Budget:
    """Tracks Binance's reported weight usage and paces requests off it."""

    def __init__(self):
        self.used = 0
        self.updated = 0.0

    def observe(self, headers) -> None:
        raw = headers.get("X-MBX-USED-WEIGHT-1M") or headers.get("x-mbx-used-weight-1m")
        if raw:
            try:
                self.used = int(raw)
                self.updated = time.time()
            except ValueError:
                pass

    async def gate(self) -> None:
        if self.used >= WEIGHT_HARD:
            # wait out the rest of the current minute
            wait = 60 - (time.time() % 60) + 1
            log.warning("weight %d/%d — pausing %.0fs for the window to reset",
                        self.used, WEIGHT_LIMIT, wait)
            await asyncio.sleep(wait)
            self.used = 0
        elif self.used >= WEIGHT_SOFT:
            await asyncio.sleep(0.5)


class Writer:
    """Append-only JSONL, one file per stream per UTC day (crash-safe)."""

    def __init__(self, root: Path = REC_DIR):
        self.root = root
        self._handles: dict[tuple[str, str], object] = {}

    def _fh(self, stream: str):
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        key = (stream, day)
        if key not in self._handles:
            for (s, d), fh in list(self._handles.items()):
                if s == stream:
                    fh.close()
                    del self._handles[(s, d)]
            path = self.root / stream / f"{day}.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            self._handles[key] = path.open("a", buffering=1 << 16)
        return self._handles[key]

    def write(self, stream: str, rec: dict) -> None:
        self._fh(stream).write(json.dumps(rec, separators=(",", ":")) + "\n")

    def flush(self) -> None:
        for fh in self._handles.values():
            fh.flush()

    def close(self) -> None:
        self.flush()
        for fh in self._handles.values():
            fh.close()
        self._handles.clear()


class DerivativesRecorder:
    def __init__(self, symbols: list[str], market: str = "um",
                 oi_interval: float = 60.0, ratio_interval: float = 900.0,
                 writer: Writer | None = None):
        self.symbols = symbols
        self.market = market
        self.oi_interval = oi_interval
        self.ratio_interval = ratio_interval
        self.w = writer or Writer()
        self.budget = Budget()
        self.stats = {"oi": 0, "ratios": 0, "funding": 0, "liq": 0,
                      "book": 0, "errors": 0, "started": time.time()}
        self._last_fd_call = 0.0

    # ── REST ────────────────────────────────────────────────────────────────
    async def _get(self, session, url, params, futures_data=False, retries=3):
        for attempt in range(retries):
            if futures_data:
                gap = time.time() - self._last_fd_call
                if gap < FUTURES_DATA_MIN_SPACING:
                    await asyncio.sleep(FUTURES_DATA_MIN_SPACING - gap)
                self._last_fd_call = time.time()
            else:
                await self.budget.gate()
            try:
                async with session.get(url, params=params,
                                       timeout=aiohttp.ClientTimeout(total=20)) as r:
                    if not futures_data:
                        self.budget.observe(r.headers)
                    if r.status in (429, 418):
                        wait = float(r.headers.get("Retry-After", 0) or 0)
                        wait = wait or (60 if r.status == 429 else 300)
                        log.error("HTTP %s from Binance — backing off %.0fs "
                                  "(used weight %s)", r.status, wait,
                                  r.headers.get("X-MBX-USED-WEIGHT-1M", "?"))
                        await asyncio.sleep(wait)
                        continue
                    r.raise_for_status()
                    return await r.json()
            except asyncio.CancelledError:
                raise
            except Exception as e:                              # noqa: BLE001
                if attempt == retries - 1:
                    self.stats["errors"] += 1
                    log.debug("GET failed %s: %s", url, e)
                    return None
                await asyncio.sleep(0.5 * 2 ** attempt)
        return None

    async def _poll_oi(self, session) -> None:
        """Open interest for every symbol. /fapi/v1/openInterest is weight 1."""
        ep = endpoints(self.market)
        url = ep["rest"] + "/fapi/v1/openInterest"
        while True:
            t0 = time.time()
            for sym in self.symbols:
                d = await self._get(session, url, {"symbol": sym})
                if d:
                    self.w.write("open_interest", {
                        "ts": int(d.get("time", time.time() * 1000)),
                        "symbol": d.get("symbol", sym),
                        "oi": float(d.get("openInterest", 0)),
                    })
                    self.stats["oi"] += 1
            self.w.flush()
            await asyncio.sleep(max(self.oi_interval - (time.time() - t0), 1.0))

    async def _poll_premium(self, session) -> None:
        """
        Mark price + funding for EVERY symbol in a single call (weight 10).

        This replaces the `!markPrice@arr` websocket. It is cheaper than it
        looks — one request covers all 855 perps — and unlike the stream it
        works on networks where Binance's edge silently drops market-data
        pushes, which is a real and hard-to-notice failure mode.
        """
        ep = endpoints(self.market)
        url = ep["rest"] + "/fapi/v1/premiumIndex"
        keep = set(self.symbols)
        while True:
            t0 = time.time()
            rows = await self._get(session, url, None)
            for d in rows or []:
                if d.get("symbol") not in keep:
                    continue
                self.w.write("funding", {
                    "ts": int(d.get("time", time.time() * 1000)),
                    "symbol": d["symbol"],
                    "mark": float(d.get("markPrice") or 0),
                    "index": float(d.get("indexPrice") or 0),
                    "funding_rate": float(d.get("lastFundingRate") or 0),
                    "next_funding": d.get("nextFundingTime"),
                })
                self.stats["funding"] += 1
            self.w.flush()
            await asyncio.sleep(max(self.oi_interval - (time.time() - t0), 1.0))

    async def _poll_ratios(self, session) -> None:
        """
        Positioning ratios. These live on the stricter /futures/data/ bucket, so
        they are polled slowly and spaced by hand.
        """
        ep = endpoints(self.market)
        wanted = [
            ("topLongShortPositionRatio", "top_position_ratio"),
            ("topLongShortAccountRatio", "top_account_ratio"),
            ("globalLongShortAccountRatio", "global_account_ratio"),
            ("takerlongshortRatio", "taker_ratio"),
        ]
        while True:
            t0 = time.time()
            for path, stream in wanted:
                url = f"{ep['rest']}/futures/data/{path}"
                for sym in self.symbols:
                    rows = await self._get(session, url,
                                           {"symbol": sym, "period": "5m", "limit": 1},
                                           futures_data=True)
                    if rows:
                        rec = dict(rows[-1])
                        rec["symbol"] = sym
                        self.w.write(stream, rec)
                        self.stats["ratios"] += 1
            self.w.flush()
            await asyncio.sleep(max(self.ratio_interval - (time.time() - t0), 5.0))

    # ── websockets (zero REST cost, all-market) ─────────────────────────────
    async def _ws(self, streams: list[str], handler, label: str) -> None:
        base = endpoints(self.market)["ws"].split("?")[0].rstrip("/")
        url = base if base.endswith("/ws") else f"{base}/ws"
        backoff = 1.0
        while True:
            try:
                async with websockets.connect(url, ping_interval=20,
                                              ping_timeout=20, max_queue=8192) as ws:
                    await ws.send(json.dumps({"method": "SUBSCRIBE",
                                              "params": streams, "id": 1}))
                    log.info("ws[%s] subscribed", label)
                    backoff = 1.0
                    async for raw in ws:
                        try:
                            handler(json.loads(raw))
                        except Exception:                       # noqa: BLE001
                            pass
            except asyncio.CancelledError:
                raise
            except Exception as e:                              # noqa: BLE001
                log.warning("ws[%s] dropped (%s), retry in %.0fs", label, e, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60)

    def _on_markprice(self, msg) -> None:
        rows = msg if isinstance(msg, list) else [msg]
        keep = set(self.symbols)
        for d in rows:
            if d.get("e") != "markPriceUpdate" or d.get("s") not in keep:
                continue
            self.w.write("funding", {
                "ts": d["E"], "symbol": d["s"], "mark": float(d["p"]),
                "index": float(d.get("i", 0) or 0),
                "funding_rate": float(d.get("r", 0) or 0),
                "next_funding": d.get("T"),
            })
            self.stats["funding"] += 1

    def _on_forceorder(self, msg) -> None:
        rows = msg if isinstance(msg, list) else [msg]
        for d in rows:
            if d.get("e") != "forceOrder":
                continue
            o = d["o"]
            self.w.write("liquidations", {
                "ts": d["E"], "symbol": o["s"], "side": o["S"],
                "price": float(o["ap"] or o["p"]),
                "qty": float(o["z"] or o["q"]),
                "usd": float(o["ap"] or o["p"]) * float(o["z"] or o["q"]),
            })
            self.stats["liq"] += 1

    def _on_bookticker(self, msg) -> None:
        d = msg
        if "s" not in d or d.get("s") not in set(self.symbols):
            return
        try:
            bid, ask = float(d["b"]), float(d["a"])
            bq, aq = float(d["B"]), float(d["A"])
        except (KeyError, ValueError):
            return
        mid = (bid + ask) / 2
        self.w.write("book", {
            "ts": d.get("E", int(time.time() * 1000)), "symbol": d["s"],
            "bid": bid, "ask": ask, "bid_qty": bq, "ask_qty": aq,
            "spread_bps": (ask - bid) / mid * 1e4 if mid > 0 else None,
            "imbalance": (bq - aq) / (bq + aq) if (bq + aq) > 0 else None,
        })
        self.stats["book"] += 1

    async def _liq_watchdog(self, grace: float = 300.0) -> None:
        """
        Liquidations are websocket-only — there is no REST equivalent
        (`allForceOrders` was retired, `forceOrders` is account-scoped). So if
        the stream is silently dropped by the network, the gap is invisible
        unless we say so. Across ALL Binance perps, five minutes with zero
        liquidations does not happen in a live market.
        """
        await asyncio.sleep(grace)
        if self.stats["liq"] == 0:
            log.error(
                "no liquidations in %.0fs across all perps — the !forceOrder "
                "stream is not being delivered to this host. Every other stream "
                "keeps recording. There is NO REST fallback for market-wide "
                "liquidations, so to capture them run this from a host that can "
                "reach fstream market data, or use a third-party feed. As a "
                "partial substitute, sharp OI drops alongside a price move are "
                "recoverable from the open_interest stream.", grace)

    async def _heartbeat(self) -> None:
        while True:
            await asyncio.sleep(120)
            up = (time.time() - self.stats["started"]) / 60
            log.info("recorded %.0fmin | oi=%d ratios=%d funding=%d liq=%d book=%d "
                     "errors=%d | weight %d/%d",
                     up, self.stats["oi"], self.stats["ratios"],
                     self.stats["funding"], self.stats["liq"], self.stats["book"],
                     self.stats["errors"], self.budget.used, WEIGHT_LIMIT)
            self.w.flush()

    async def run(self, book: bool = False) -> None:
        log.info("recording %d symbols -> %s", len(self.symbols), REC_DIR)
        log.info("  open interest every %.0fs (weight %d/min of %d budget)",
                 self.oi_interval, int(len(self.symbols) * 60 / self.oi_interval),
                 WEIGHT_LIMIT)
        log.info("  positioning ratios every %.0fs on the /futures/data bucket",
                 self.ratio_interval)
        log.info("  mark price + funding every %.0fs (all %d symbols in 1 call, weight 10)",
                 self.oi_interval, len(self.symbols))
        log.info("  liquidations%s via all-market websocket (0 weight)",
                 " + book" if book else "")

        conn = aiohttp.TCPConnector(limit=8)
        async with aiohttp.ClientSession(connector=conn) as session:
            tasks = [
                asyncio.create_task(self._poll_oi(session)),
                asyncio.create_task(self._poll_premium(session)),
                asyncio.create_task(self._poll_ratios(session)),
                asyncio.create_task(self._ws(["!forceOrder@arr"],
                                             self._on_forceorder, "forceOrder")),
                asyncio.create_task(self._liq_watchdog()),
                asyncio.create_task(self._heartbeat()),
            ]
            if book:
                tasks.append(asyncio.create_task(
                    self._ws(["!bookTicker"], self._on_bookticker, "bookTicker")))
            try:
                await asyncio.gather(*tasks)
            finally:
                self.w.close()


# ── funding backfill (this one IS retrievable historically) ────────────────

async def backfill_funding(symbols: list[str], market: str = "um",
                           writer: Writer | None = None) -> int:
    """`/fapi/v1/fundingRate` reaches back to listing, so it needs no daemon."""
    ep = endpoints(market)
    url = ep["rest"] + "/fapi/v1/fundingRate"
    w = writer or Writer()
    budget = Budget()
    n = 0
    async with aiohttp.ClientSession() as session:
        for sym in symbols:
            start = None
            while True:
                await budget.gate()
                params = {"symbol": sym, "limit": 1000}
                if start:
                    params["startTime"] = start
                try:
                    async with session.get(url, params=params,
                                           timeout=aiohttp.ClientTimeout(total=30)) as r:
                        budget.observe(r.headers)
                        if r.status in (429, 418):
                            await asyncio.sleep(60)
                            continue
                        r.raise_for_status()
                        rows = await r.json()
                except Exception as e:                          # noqa: BLE001
                    log.warning("funding backfill %s: %s", sym, e)
                    break
                if not rows:
                    break
                for d in rows:
                    w.write("funding_hist", {
                        "ts": d["fundingTime"], "symbol": d["symbol"],
                        "funding_rate": float(d["fundingRate"]),
                        "mark": float(d.get("markPrice") or 0),
                    })
                    n += 1
                if len(rows) < 1000:
                    break
                start = rows[-1]["fundingTime"] + 1
            log.info("funding backfill %-14s total %d rows", sym, n)
    w.close()
    return n
