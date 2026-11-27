"""
Multi-exchange live scanner (Bybit / OKX / Gate / MEXC / KuCoin / Bitget / …).

Those venues have no free bulk 1m archive, so research stays Binance-only —
but detection does not have to. Trick used here: `fetch_tickers()` returns the
rolling 24h quote volume for EVERY symbol in a single request. Sample it every
few seconds and the delta is the flow that happened in that window:

    dV(t) = quoteVolume24h(t) - quoteVolume24h(t - Δ)

So one HTTP request per exchange per cycle covers the entire venue, instead of
one request per symbol. Detection latency is the poll interval, not
symbols/concurrency × rate limit.

Caveat, stated plainly: because the window is rolling, dV also subtracts the
flow from the same Δ exactly 24h ago, so dV can go slightly negative on a quiet
pair. That noise is a rounding error next to a 30× spike, but it means this
channel is a *detector*, not a measurement — size and confirm on the venue's
own candles before acting.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import defaultdict, deque

log = logging.getLogger("vss.live_ccxt")

CCXT_ID_MAP = {"gate": "gateio"}


class DeltaState:
    """
    Rolling (timestamp, volume-delta) samples for one symbol.

    Rates are computed as total-volume / total-elapsed over a window, NOT as a
    median or mean of per-sample rates. That distinction matters: exchanges
    cache the 24h ticker, so at a 3-5s poll most samples come back with dv=0
    and only occasionally flush a real number. Averaging per-sample rates makes
    the baseline collapse toward zero and every flush then looks like a 1000x
    spike. Time-weighting is immune to that — the zeros contribute elapsed time
    but no volume, which is exactly right.
    """

    __slots__ = ("last_qv", "last_ts", "samples", "last_alert_ts", "last_price")

    def __init__(self):
        self.last_qv: float | None = None
        self.last_ts: float = 0.0
        self.samples: deque[tuple[float, float]] = deque()   # (ts, dv)
        self.last_alert_ts: float = 0.0
        self.last_price: float = 0.0

    def add(self, ts: float, dv: float, window_s: float) -> None:
        self.samples.append((ts, dv))
        cutoff = ts - window_s
        while self.samples and self.samples[0][0] < cutoff:
            self.samples.popleft()

    def rate(self, now: float, lookback_s: float) -> tuple[float, float]:
        """(per-minute volume rate, seconds actually covered) over `lookback_s`."""
        cutoff = now - lookback_s
        vol = sum(dv for ts, dv in self.samples if ts >= cutoff)
        span = now - max(cutoff, self.samples[0][0]) if self.samples else 0.0
        if span <= 0:
            return 0.0, 0.0
        return vol * 60.0 / span, span

    def span(self, now: float) -> float:
        return now - self.samples[0][0] if self.samples else 0.0


class CcxtDeltaScanner:
    """Poll `fetch_tickers` and alert on volume-delta spikes."""

    def __init__(
        self,
        exchange_ids: list[str],
        sink,
        market_type: str = "swap",
        quote: str = "USDT",
        interval_s: float = 5.0,
        fast_window_s: float = 60.0,
        baseline_window_s: float = 1800.0,
        min_history_s: float = 600.0,
        ma_ratio_min: float = 15.0,
        min_spike_quote_vol: float = 20_000.0,
        min_base_quote_vol: float = 500.0,
        vol24h_min: float = 240_000.0,
        vol24h_max: float = 48_000_000.0,
        cooldown_s: float = 300.0,
    ):
        self.exchange_ids = exchange_ids
        self.sink = sink
        self.market_type = market_type
        self.quote = quote
        self.interval_s = interval_s
        self.fast_window_s = fast_window_s
        self.baseline_window_s = baseline_window_s
        self.min_history_s = min_history_s
        self.ma_ratio_min = ma_ratio_min
        self.min_spike_quote_vol = min_spike_quote_vol
        self.min_base_quote_vol = min_base_quote_vol
        self.vol24h_min = vol24h_min
        self.vol24h_max = vol24h_max
        self.cooldown_s = cooldown_s
        self.state: dict[str, dict[str, DeltaState]] = defaultdict(dict)
        self.stats = {"cycles": 0, "alerts": 0, "errors": 0}

    def _get_exchange(self, ex_id: str):
        import ccxt.async_support as ccxt
        cls = getattr(ccxt, CCXT_ID_MAP.get(ex_id, ex_id))
        return cls({"enableRateLimit": True,
                    "options": {"defaultType": self.market_type}})

    def _eligible(self, symbol: str, t: dict) -> bool:
        if f"/{self.quote}" not in symbol:
            return False
        qv = t.get("quoteVolume") or 0
        return self.vol24h_min <= qv <= self.vol24h_max

    async def _poll(self, ex_id: str, ex) -> list[dict]:
        tickers = await ex.fetch_tickers()
        now = time.time()
        book = self.state[ex_id]
        alerts = []

        for symbol, t in tickers.items():
            if not self._eligible(symbol, t):
                continue
            qv = float(t.get("quoteVolume") or 0)
            px = float(t.get("last") or 0)
            st = book.get(symbol)
            if st is None:
                st = book[symbol] = DeltaState()
                st.last_qv, st.last_ts, st.last_price = qv, now, px
                continue

            dv = max(qv - st.last_qv, 0.0)
            st.last_qv, st.last_ts, st.last_price = qv, now, px
            st.add(now, dv, self.baseline_window_s)

            # Need a real stretch of history before any ratio means anything.
            if st.span(now) < self.min_history_s:
                continue

            fast, fast_span = st.rate(now, self.fast_window_s)
            slow, _ = st.rate(now, self.baseline_window_s)
            if fast_span < self.fast_window_s * 0.5 or slow <= 0:
                continue

            ratio = fast / slow
            if (ratio >= self.ma_ratio_min
                    and fast >= self.min_spike_quote_vol
                    and slow >= self.min_base_quote_vol
                    and now - st.last_alert_ts >= self.cooldown_s):
                st.last_alert_ts = now
                alerts.append({
                    "symbol": symbol,
                    "market": f"{ex_id}:{self.market_type}",
                    "ts": int(now * 1000),
                    "detected_ts": int(now * 1000),
                    "elapsed_s": round(fast_span, 1),
                    "phase": "delta",
                    "price": px,
                    "spike_quote_vol": fast,
                    "base_ma": slow,
                    "ma_ratio": ratio,
                    "prev_ratio": 0.0,      # not defined for a rate-based detector
                    "taker_buy_share": 0.0,
                    "ret_spike": (t.get("percentage") or 0) / 100.0,
                    "vol_24h": qv,
                })
        return alerts

    async def _run_exchange(self, ex_id: str) -> None:
        ex = self._get_exchange(ex_id)
        try:
            await ex.load_markets()
            log.info("[%s] %d markets loaded", ex_id, len(ex.markets or {}))
            while True:
                t0 = time.time()
                try:
                    for a in await self._poll(ex_id, ex):
                        self.stats["alerts"] += 1
                        await self.sink.send(a)
                    self.stats["cycles"] += 1
                except asyncio.CancelledError:
                    raise
                except Exception as e:                          # noqa: BLE001
                    self.stats["errors"] += 1
                    log.warning("[%s] poll error: %s", ex_id, e)
                await asyncio.sleep(max(self.interval_s - (time.time() - t0), 0.5))
        finally:
            try:
                await ex.close()
            except Exception:                                   # noqa: BLE001
                pass

    async def run(self) -> None:
        log.info("ccxt delta scanner: %s (%s, every %.1fs, ratio>=%.1f, min $%s/min)",
                 ", ".join(self.exchange_ids), self.market_type, self.interval_s,
                 self.ma_ratio_min, f"{self.min_spike_quote_vol:,.0f}")
        await asyncio.gather(*(self._run_exchange(e) for e in self.exchange_ids))
