"""
Universe selection — the low-liquidity band where a whale can actually move price.

A pair only makes the list if its 24h dollar volume sits inside the configured
band. Too dead and you cannot get filled; too deep and no single actor can
spike it.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

import aiohttp

from .config import DATA_DIR, UniverseConfig, endpoints

log = logging.getLogger("vss.universe")


async def fetch_tickers(market: str) -> list[dict]:
    ep = endpoints(market)
    async with aiohttp.ClientSession() as session:
        async with session.get(ep["rest"] + ep["ticker_24h"],
                               timeout=aiohttp.ClientTimeout(total=60)) as r:
            r.raise_for_status()
            tickers = await r.json()
        async with session.get(ep["rest"] + ep["exchange_info"],
                               timeout=aiohttp.ClientTimeout(total=60)) as r:
            r.raise_for_status()
            info = await r.json()

    live = {
        s["symbol"]
        for s in info.get("symbols", [])
        if s.get("status") in ("TRADING", None)
        and s.get("contractType", "PERPETUAL") == "PERPETUAL"
    }
    return [t for t in tickers if t.get("symbol") in live]


def select(tickers: list[dict], cfg: UniverseConfig) -> list[dict]:
    rows = []
    for t in tickers:
        sym = t.get("symbol", "")
        if not sym.endswith(cfg.quote) or sym in cfg.exclude:
            continue
        try:
            qv = float(t.get("quoteVolume") or 0)
            px = float(t.get("lastPrice") or 0)
            chg = float(t.get("priceChangePercent") or 0)
            trades = float(t.get("count") or 0)
        except (TypeError, ValueError):
            continue
        if px <= cfg.min_price or qv <= 0:
            continue
        if not (cfg.vol24h_min <= qv <= cfg.vol24h_max):
            continue
        rows.append({
            "symbol": sym,
            "price": px,
            "quote_volume_24h": qv,
            "vol_1h_est": qv / 24.0,
            "change_24h": chg,
            "trades_24h": trades,
        })
    # thinnest first — that is where the manipulation shows up hardest
    rows.sort(key=lambda r: r["quote_volume_24h"])
    return rows[: cfg.max_symbols]


def universe_path(market: str) -> Path:
    return DATA_DIR / f"universe_{market}.json"


def save(market: str, rows: list[dict]) -> Path:
    path = universe_path(market)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows, indent=2))
    return path


def load(market: str) -> list[str]:
    path = universe_path(market)
    if not path.exists():
        return []
    return [r["symbol"] for r in json.loads(path.read_text())]


async def build(cfg: UniverseConfig) -> list[dict]:
    tickers = await fetch_tickers(cfg.market)
    rows = select(tickers, cfg)
    log.info(
        "universe: %d/%d %s pairs with 24h vol $%s-$%s",
        len(rows), len(tickers), cfg.market,
        f"{cfg.vol24h_min:,.0f}", f"{cfg.vol24h_max:,.0f}",
    )
    return rows


def run_build(cfg: UniverseConfig) -> list[dict]:
    return asyncio.run(build(cfg))
