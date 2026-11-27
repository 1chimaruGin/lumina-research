"""
Live scanner — websocket, intrabar, sub-second.

Why not REST polling: the existing `strategy.py` scanner walks ~200 pairs in
chunks of 8 with a 1s pause and a 45s outer loop, so a spike can be minutes old
before it is seen. On a pair that runs 40% in three minutes, that is the whole
move. Here every pair streams its 1m kline continuously and the ratio is
recomputed on each tick, so detection lands within the same second the whale's
order prints.

Baselines are seeded from REST on startup and rolled forward on every closed
candle, using the exact same definition as `detect.py`, so a live alert and a
backtest event describe the same object.

One nuance worth understanding: an in-progress candle is compared against a
FULL-candle baseline. That is deliberately conservative — 20× the baseline
achieved 8 seconds into the minute is a far bigger event than 20× over the
whole minute, and it is the version you can actually trade.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque

import aiohttp
import websockets

from .config import DetectConfig, endpoints
from .detect import live_ratios

log = logging.getLogger("vss.live")

STREAMS_PER_CONN = 100
HISTORY = 240  # closed bars kept per symbol


class SymbolState:
    __slots__ = ("vols", "last_open_time", "alerted_open_time", "last_price")

    def __init__(self):
        self.vols: deque[float] = deque(maxlen=HISTORY)
        self.last_open_time: int = 0
        self.alerted_open_time: int = 0
        self.last_price: float = 0.0


class LiveScanner:
    def __init__(
        self,
        market: str,
        symbols: list[str],
        cfg: DetectConfig,
        sink,
        min_elapsed_s: float = 3.0,
        realert_bars: int = 5,
    ):
        self.market = market
        self.symbols = symbols
        self.cfg = cfg
        self.sink = sink
        self.min_elapsed_s = min_elapsed_s
        self.realert_bars = realert_bars
        self.state: dict[str, SymbolState] = {s: SymbolState() for s in symbols}
        self.stats = {
            "messages": 0, "alerts": 0, "started": time.time(),
            "last_msg": 0.0, "reconnects": 0,
        }
        self._cooldown: dict[str, int] = {}

    # ── seeding ────────────────────────────────────────────────────────────
    async def seed(self, concurrency: int = 8) -> None:
        """Pull the trailing baseline for every symbol over REST."""
        from .klines import fetch_rest_klines

        need = max(self.cfg.ma_window + 5, 60)
        sem = asyncio.Semaphore(concurrency)

        async with aiohttp.ClientSession() as session:
            async def one(sym: str):
                async with sem:
                    try:
                        df = await fetch_rest_klines(session, self.market, sym, limit=need)
                    except Exception as e:                      # noqa: BLE001
                        log.warning("seed failed %s: %s", sym, e)
                        return
                if df.empty:
                    return
                col = "quote_volume" if self.cfg.vol_col == "quote" else "volume"
                st = self.state[sym]
                # last row is the in-progress candle — never seed the baseline with it
                for v in df[col].to_numpy(dtype=float)[:-1][-HISTORY:]:
                    st.vols.append(float(v))
                st.last_open_time = int(df["ts"].iat[-1])
                st.last_price = float(df["close"].iat[-1])

            await asyncio.gather(*(one(s) for s in self.symbols))

        seeded = sum(1 for s in self.state.values() if len(s.vols) >= self.cfg.ma_window)
        log.info("seeded %d/%d symbols with >=%d bars of baseline",
                 seeded, len(self.symbols), self.cfg.ma_window)

    # ── evaluation ─────────────────────────────────────────────────────────
    def _evaluate(self, sym: str, k: dict) -> dict | None:
        st = self.state[sym]
        if len(st.vols) < self.cfg.ma_window:
            return None

        open_time = int(k["t"])
        closed = bool(k["x"])
        qv = float(k["q"])          # quote (USD) volume so far this candle
        bv = float(k["v"])
        cur = qv if self.cfg.vol_col == "quote" else bv
        o, h, l, c = float(k["o"]), float(k["h"]), float(k["l"]), float(k["c"])
        st.last_price = c

        elapsed = max((time.time() * 1000 - open_time) / 1000.0, 0.0)

        # roll the baseline forward once the candle closes
        if closed and open_time != st.last_open_time:
            st.last_open_time = open_time

        if elapsed < self.min_elapsed_s:
            return None
        # one alert per candle, plus a per-symbol cooldown in bars
        if st.alerted_open_time == open_time:
            return None
        if open_time - self._cooldown.get(sym, 0) < self.realert_bars * 60_000:
            return None

        r = live_ratios(list(st.vols), cur, self.cfg.ma_window)
        cfgd = self.cfg

        if cfgd.prev_ratio_min > 0 and r["prev_ratio"] < cfgd.prev_ratio_min:
            return None
        if cfgd.ma_ratio_min > 0 and r["ma_ratio"] < cfgd.ma_ratio_min:
            return None
        if cfgd.z_min > 0 and r["z"] < cfgd.z_min:
            return None
        if qv < cfgd.min_spike_quote_vol:
            return None
        if r["base_ma"] < cfgd.min_base_quote_vol:
            return None
        if cfgd.require_close_gt_open and c < o:
            return None

        taker_buy_quote = float(k.get("Q", 0.0))
        st.alerted_open_time = open_time
        self._cooldown[sym] = open_time

        return {
            "symbol": sym,
            "market": self.market,
            "ts": open_time,
            "detected_ts": int(time.time() * 1000),
            "elapsed_s": round(elapsed, 1),
            "phase": "closed" if closed else "intrabar",
            "price": c,
            "open": o, "high": h, "low": l, "close": c,
            "spike_quote_vol": qv,
            "base_ma": r["base_ma"],
            "prev_ratio": r["prev_ratio"],
            "ma_ratio": r["ma_ratio"],
            "z": r["z"],
            "trades": int(k.get("n", 0)),
            "taker_buy_share": (taker_buy_quote / qv) if qv > 0 else 0.0,
            "ret_spike": (c / o - 1.0) if o > 0 else 0.0,
            "range_pct": ((h - l) / o) if o > 0 else 0.0,
            "zone_high": h,
            "zone_low": l,
            "zone_mid": (max(o, c) + min(o, c)) / 2,
        }

    async def _handle(self, msg: dict) -> None:
        data = msg.get("data") or msg
        if data.get("e") != "kline":
            return
        sym = data["s"]
        st = self.state.get(sym)
        if st is None:
            return
        k = data["k"]
        self.stats["messages"] += 1
        self.stats["last_msg"] = time.time()

        alert = self._evaluate(sym, k)

        if bool(k["x"]):
            col_val = float(k["q"]) if self.cfg.vol_col == "quote" else float(k["v"])
            st.vols.append(col_val)

        if alert:
            self.stats["alerts"] += 1
            await self.sink.send(alert)

    # ── connections ────────────────────────────────────────────────────────
    async def _conn(self, chunk: list[str], idx: int) -> None:
        """
        One connection per chunk of symbols.

        Subscription is sent as an explicit SUBSCRIBE frame rather than encoded
        in the URL path. The path form is documented but is not honoured on
        every Binance edge — fstream in particular will complete the handshake
        and then push nothing at all, which looks exactly like a quiet market.
        The frame form is acknowledged, so a silent stream is distinguishable
        from a rejected one.
        """
        base = endpoints(self.market)["ws"].split("?")[0].rstrip("/")
        url = base if base.endswith("/ws") else f"{base}/ws"
        params = [f"{s.lower()}@kline_1m" for s in chunk]
        backoff = 1.0

        while True:
            try:
                async with websockets.connect(
                    url, ping_interval=20, ping_timeout=20,
                    max_queue=4096, close_timeout=5,
                ) as ws:
                    await ws.send(json.dumps({
                        "method": "SUBSCRIBE", "params": params, "id": idx + 1,
                    }))
                    log.info("ws[%d] connected, subscribed to %d streams",
                             idx, len(params))
                    backoff = 1.0
                    asyncio.create_task(self._watchdog(idx))
                    async for raw in ws:
                        try:
                            await self._handle(json.loads(raw))
                        except Exception as e:                  # noqa: BLE001
                            log.debug("handle error: %s", e)
            except asyncio.CancelledError:
                raise
            except Exception as e:                              # noqa: BLE001
                self.stats["reconnects"] += 1
                log.warning("ws[%d] dropped (%s), reconnecting in %.0fs",
                            idx, e, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60)

    async def _watchdog(self, idx: int, grace: float = 45.0) -> None:
        """A connected-but-silent stream is the failure mode that hides."""
        before = self.stats["messages"]
        await asyncio.sleep(grace)
        if self.stats["messages"] == before:
            log.error(
                "ws[%d] connected but received NO market data in %.0fs. "
                "The subscription was accepted and nothing is being pushed — "
                "this is a venue/network problem, not a quiet market. "
                "Check whether %s market data is reachable from this host "
                "(REST can work while the stream is blocked); try --market spot "
                "to confirm the scanner itself is healthy.",
                idx, grace, self.market,
            )

    async def _heartbeat(self, every: float = 60.0) -> None:
        while True:
            await asyncio.sleep(every)
            age = time.time() - self.stats["last_msg"] if self.stats["last_msg"] else -1
            log.info(
                "heartbeat: %d msgs, %d alerts, %d reconnects, last msg %.0fs ago, %d symbols",
                self.stats["messages"], self.stats["alerts"],
                self.stats["reconnects"], age, len(self.symbols),
            )

    async def run(self) -> None:
        await self.seed()
        chunks = [self.symbols[i:i + STREAMS_PER_CONN]
                  for i in range(0, len(self.symbols), STREAMS_PER_CONN)]
        log.info("live scanner: %d symbols over %d connections (ma=%d, ma_ratio>=%.1f, "
                 "prev_ratio>=%.1f, min $%s/candle)",
                 len(self.symbols), len(chunks), self.cfg.ma_window,
                 self.cfg.ma_ratio_min, self.cfg.prev_ratio_min,
                 f"{self.cfg.min_spike_quote_vol:,.0f}")
        tasks = [asyncio.create_task(self._conn(c, i)) for i, c in enumerate(chunks)]
        tasks.append(asyncio.create_task(self._heartbeat()))
        await asyncio.gather(*tasks)
