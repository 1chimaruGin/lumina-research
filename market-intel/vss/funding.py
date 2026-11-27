"""
Funding cost for perp holds.

Every ranking result in this project holds a perpetual for up to 30 days and
never charged carry. That is not a rounding error: BLESSUSDT pays on a 4-HOUR
interval (not the usual 8), so a 0.025% rate is 6 payments a day — about 4.5%
a month against a long. On a strategy whose whole edge is a 2x hit rate, that
matters.

Archived monthly, free:
    futures/um/monthly/fundingRate/{SYM}/{SYM}-fundingRate-{YYYY-MM}.zip
    columns: calc_time, funding_interval_hours, last_funding_rate

Sign convention: a POSITIVE rate means longs pay shorts. So for a long position
the cost is +sum(rate) over the hold, and for a short it is -sum(rate).

The interval column must be read per row rather than assumed — Binance moves
symbols between 8h and 4h funding, and assuming 8h silently halves the cost on
every 4h symbol.
"""

from __future__ import annotations

import asyncio
import io
import logging
import zipfile
from datetime import date, timedelta
from pathlib import Path

import aiohttp
import numpy as np
import pandas as pd

from .config import DATA_DIR, endpoints

log = logging.getLogger("vss.funding")


def store_path(market: str, symbol: str) -> Path:
    return DATA_DIR / "funding" / market / f"{symbol}-funding.parquet"


def _months(start: date, end: date) -> list[str]:
    out, cur = [], date(start.year, start.month, 1)
    while cur <= end:
        out.append(cur.strftime("%Y-%m"))
        cur = (cur + timedelta(days=32)).replace(day=1)
    return out


def _parse(raw: bytes) -> pd.DataFrame:
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        with zf.open(zf.namelist()[0]) as fh:
            df = pd.read_csv(fh)
    if df.empty:
        return pd.DataFrame(columns=["ts", "interval_h", "rate"])
    if "calc_time" not in df.columns:
        df.columns = ["calc_time", "funding_interval_hours", "last_funding_rate"][:len(df.columns)]
    ts = pd.to_numeric(df["calc_time"], errors="coerce")
    if len(ts) and ts.iloc[0] > 1e14:            # microseconds in newer files
        ts = ts // 1000
    return pd.DataFrame({
        "ts": ts,
        "interval_h": pd.to_numeric(df.get("funding_interval_hours"),
                                    errors="coerce").fillna(8),
        "rate": pd.to_numeric(df.get("last_funding_rate"), errors="coerce"),
    }).dropna(subset=["ts", "rate"])


async def download_many(market: str, symbols: list[str], start: date, end: date,
                        concurrency: int = 16) -> dict[str, int]:
    sem = asyncio.Semaphore(concurrency)
    base = endpoints(market)["vision"]
    out: dict[str, int] = {}
    conn = aiohttp.TCPConnector(limit=concurrency * 2)

    async def grab(session, sym, m):
        url = f"{base}/monthly/fundingRate/{sym}/{sym}-fundingRate-{m}.zip"
        for attempt in range(3):
            async with sem:
                try:
                    async with session.get(
                            url, timeout=aiohttp.ClientTimeout(total=60)) as r:
                        if r.status == 404:
                            return None
                        r.raise_for_status()
                        return _parse(await r.read())
                except Exception:                               # noqa: BLE001
                    if attempt == 2:
                        return None
            await asyncio.sleep(0.4 * 2 ** attempt)
        return None

    async with aiohttp.ClientSession(connector=conn) as session:
        for i, sym in enumerate(symbols, 1):
            frames = await asyncio.gather(
                *(grab(session, sym, m) for m in _months(start, end)))
            frames = [f for f in frames if f is not None and not f.empty]
            if not frames:
                out[sym] = 0
                continue
            df = (pd.concat(frames, ignore_index=True)
                    .drop_duplicates(subset="ts", keep="last")
                    .sort_values("ts").reset_index(drop=True))
            p = store_path(market, sym)
            p.parent.mkdir(parents=True, exist_ok=True)
            df.to_parquet(p, index=False)
            out[sym] = len(df)
            if i % 25 == 0 or i == len(symbols):
                log.info("[%d/%d] funding rows so far: %d", i, len(symbols),
                         sum(out.values()))
    return out


def load(market: str, symbol: str) -> pd.DataFrame:
    p = store_path(market, symbol)
    if not p.exists():
        return pd.DataFrame(columns=["ts", "interval_h", "rate"])
    return pd.read_parquet(p)


def cost(market: str, symbol: str, start_ts: int, end_ts: int,
         side: int = 1, cache: dict | None = None) -> float:
    """
    Funding paid over [start_ts, end_ts] as a fraction of notional.

    Positive result = a cost to that side. Longs pay when the rate is positive.
    """
    df = (cache or {}).get(symbol) if cache is not None else None
    if df is None:
        df = load(market, symbol)
        if cache is not None:
            cache[symbol] = df
    if df.empty:
        return np.nan
    ts = df["ts"].to_numpy()
    m = (ts >= start_ts) & (ts <= end_ts)
    if not m.any():
        return 0.0
    return float(side * df["rate"].to_numpy()[m].sum())
