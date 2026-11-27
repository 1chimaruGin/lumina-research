"""
Glue: a memory-bounded frame store plus the end-to-end steps the CLI drives.

300 symbols × 90 days of 1m bars is ~39M rows; materialising that as one dict
of DataFrames is several GB. `FrameStore` therefore keeps an LRU of decoded
frames and reloads from parquet on eviction — parquet reads are milliseconds,
so the sweep still runs while memory stays flat.
"""

from __future__ import annotations

import logging
from collections import OrderedDict
from datetime import datetime

import pandas as pd

from . import klines
from .config import Config
from .detect import detect_all, detect_symbol
from .label import DEFAULT_HORIZONS, label_events

log = logging.getLogger("vss.pipeline")


class FrameStore:
    """Dict-like, lazily loaded, LRU-bounded {symbol: DataFrame}."""

    def __init__(
        self,
        market: str,
        symbols: list[str] | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        max_cached: int = 64,
    ):
        self.market = market
        self.start = start
        self.end = end
        self.max_cached = max_cached
        self._syms = symbols or klines.stored_symbols(market)
        self._cache: OrderedDict[str, pd.DataFrame] = OrderedDict()

    # ── mapping protocol (enough for detect/label/backtest) ────────────────
    def get(self, symbol, default=None):
        if symbol not in self._syms:
            return default
        if symbol in self._cache:
            self._cache.move_to_end(symbol)
            return self._cache[symbol]
        df = klines.load(self.market, symbol, self.start, self.end)
        self._cache[symbol] = df
        while len(self._cache) > self.max_cached:
            self._cache.popitem(last=False)
        return df

    def __getitem__(self, symbol):
        df = self.get(symbol)
        if df is None:
            raise KeyError(symbol)
        return df

    def __contains__(self, symbol):
        return symbol in self._syms

    def __len__(self):
        return len(self._syms)

    def keys(self):
        return list(self._syms)

    def items(self):
        for s in self._syms:
            yield s, self.get(s)

    def bar_count(self) -> int:
        return sum(len(df) for _, df in self.items())


# ── steps ───────────────────────────────────────────────────────────────────

def build_events(
    store: FrameStore,
    cfg: Config,
    horizons=DEFAULT_HORIZONS,
    label: bool = True,
) -> pd.DataFrame:
    """Detect (and optionally label) spikes symbol by symbol."""
    parts = []
    for sym, df in store.items():
        if df is None or df.empty:
            continue
        ev = detect_symbol(df, sym, cfg.detect)
        if ev.empty:
            continue
        if label:
            ev = label_events(ev, {sym: df}, horizons=horizons, entry=cfg.exit.entry)
        if not ev.empty:
            parts.append(ev)
    if not parts:
        return pd.DataFrame()
    return (pd.concat(parts, ignore_index=True)
              .sort_values("ts")
              .reset_index(drop=True))


def coverage(store: FrameStore) -> pd.DataFrame:
    """What data do we actually have? Run this before trusting any result."""
    rows = []
    for sym, df in store.items():
        if df is None or df.empty:
            rows.append({"symbol": sym, "bars": 0})
            continue
        first, last = int(df["ts"].iat[0]), int(df["ts"].iat[-1])
        span_min = (last - first) / 60_000 + 1
        rows.append({
            "symbol": sym,
            "bars": len(df),
            "start": klines.to_dt(first),
            "end": klines.to_dt(last),
            "completeness": round(len(df) / span_min, 3) if span_min > 0 else 0.0,
            "median_quote_vol": float(df["quote_volume"].median()),
        })
    return pd.DataFrame(rows)
