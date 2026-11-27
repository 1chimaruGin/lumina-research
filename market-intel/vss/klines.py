"""
1m kline acquisition + on-disk store.

Two sources:
  * data.binance.vision — free monthly/daily ZIP archives. No API key, no rate
    limit, no 1500-bar pagination. This is the only sane way to pull months of
    1m data for 300 symbols.
  * REST /klines — for the tail (today, and the last few hours) that the
    archives have not published yet, and to seed the live scanner's baseline.

Store layout:  data/klines/{market}/{SYMBOL}-1m.parquet   (dedup'd, ts-sorted)
"""

from __future__ import annotations

import asyncio
import io
import logging
import os
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import aiohttp
import numpy as np
import pandas as pd

from .config import DATA_DIR, endpoints

log = logging.getLogger("vss.klines")

RAW_COLS = [
    "open_time", "open", "high", "low", "close", "volume", "close_time",
    "quote_volume", "trades", "taker_buy_base", "taker_buy_quote", "ignore",
]
KEEP = [
    "ts", "open", "high", "low", "close", "volume",
    "quote_volume", "trades", "taker_buy_quote",
]


def store_path(market: str, symbol: str) -> Path:
    return DATA_DIR / "klines" / market / f"{symbol}-1m.parquet"


# ── normalisation ───────────────────────────────────────────────────────────

def _normalise(df: pd.DataFrame) -> pd.DataFrame:
    """Coerce a raw kline frame to the KEEP schema with ms timestamps."""
    if df.empty:
        return pd.DataFrame(columns=KEEP)

    # Archives added a header row partway through 2025; drop it if present.
    if not str(df.iloc[0]["open_time"]).replace(".", "", 1).isdigit():
        df = df.iloc[1:]

    df = df.copy()
    for c in ("open_time", "open", "high", "low", "close", "volume",
              "quote_volume", "trades", "taker_buy_quote"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df = df.dropna(subset=["open_time", "close"])

    # Binance switched some archives to microsecond timestamps in 2025.
    ts = df["open_time"].astype("int64")
    if len(ts) and ts.iloc[0] > 1e14:
        ts = ts // 1000
    df["ts"] = ts

    out = df[KEEP].reset_index(drop=True)
    out["trades"] = out["trades"].fillna(0)
    return out


def _read_zip(raw: bytes) -> pd.DataFrame:
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        name = zf.namelist()[0]
        with zf.open(name) as fh:
            df = pd.read_csv(fh, header=None, names=RAW_COLS, dtype=str)
    return _normalise(df)


# ── data.binance.vision bulk ────────────────────────────────────────────────

def _vision_url(market: str, symbol: str, period: str, stamp: str) -> str:
    base = endpoints(market)["vision"]
    return f"{base}/{period}/klines/{symbol}/1m/{symbol}-1m-{stamp}.zip"


def _month_range(start: date, end: date) -> list[str]:
    """Whole months fully covered by [start, end]."""
    out, cur = [], date(start.year, start.month, 1)
    if cur < start:  # partial first month -> handled by the daily pass
        cur = (cur + timedelta(days=32)).replace(day=1)
    while True:
        nxt = (cur + timedelta(days=32)).replace(day=1)
        if nxt - timedelta(days=1) > end:
            break
        out.append(cur.strftime("%Y-%m"))
        cur = nxt
    return out


def _day_range(start: date, end: date, covered: set[str]) -> list[str]:
    """Days not already covered by a downloaded month."""
    out, cur = [], start
    while cur <= end:
        if cur.strftime("%Y-%m") not in covered:
            out.append(cur.strftime("%Y-%m-%d"))
        cur += timedelta(days=1)
    return out


async def _fetch(session: aiohttp.ClientSession, url: str) -> bytes | None:
    try:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=180)) as r:
            if r.status == 404:
                return None          # symbol not listed on that day — normal
            r.raise_for_status()
            return await r.read()
    except Exception as e:                                  # noqa: BLE001
        log.debug("fetch failed %s: %s", url, e)
        return None


async def download_symbol(
    session: aiohttp.ClientSession,
    market: str,
    symbol: str,
    start: date,
    end: date,
    sem: asyncio.Semaphore,
) -> int:
    """Download + merge one symbol's history. Returns total rows on disk."""
    months = _month_range(start, end)
    frames: list[pd.DataFrame] = []
    got_months: set[str] = set()

    async def grab(url: str, tag: str, bucket: set[str] | None):
        async with sem:
            raw = await _fetch(session, url)
        if raw is None:
            return
        try:
            df = _read_zip(raw)
        except Exception as e:                              # noqa: BLE001
            log.warning("bad zip %s %s: %s", symbol, tag, e)
            return
        if not df.empty:
            frames.append(df)
            if bucket is not None:
                bucket.add(tag)

    await asyncio.gather(*(
        grab(_vision_url(market, symbol, "monthly", m), m, got_months) for m in months
    ))
    days = _day_range(start, end, got_months)
    await asyncio.gather(*(
        grab(_vision_url(market, symbol, "daily", d), d, None) for d in days
    ))

    if not frames:
        return 0

    df = pd.concat(frames, ignore_index=True)
    return _merge_to_store(market, symbol, df)


def _merge_to_store(market: str, symbol: str, df: pd.DataFrame) -> int:
    path = store_path(market, symbol)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        try:
            df = pd.concat([pd.read_parquet(path), df], ignore_index=True)
        except Exception as e:                              # noqa: BLE001
            log.warning("unreadable store %s (%s), rebuilding", path, e)
    df = (
        df.drop_duplicates(subset="ts", keep="last")
          .sort_values("ts")
          .reset_index(drop=True)
    )
    _atomic_parquet(df, path)
    return len(df)


async def download_many(
    market: str,
    symbols: list[str],
    start: date,
    end: date,
    concurrency: int = 24,
) -> dict[str, int]:
    """Bulk-download many symbols. Returns {symbol: rows}."""
    sem = asyncio.Semaphore(concurrency)
    results: dict[str, int] = {}
    conn = aiohttp.TCPConnector(limit=concurrency * 2)
    async with aiohttp.ClientSession(connector=conn) as session:
        for i, sym in enumerate(symbols, 1):
            try:
                n = await download_symbol(session, market, sym, start, end, sem)
            except Exception as e:                          # noqa: BLE001
                log.warning("download failed %s: %s", sym, e)
                n = 0
            results[sym] = n
            log.info("[%d/%d] %-16s %8d bars", i, len(symbols), sym, n)
    return results


# ── REST tail / live seed ───────────────────────────────────────────────────

async def fetch_rest_klines(
    session: aiohttp.ClientSession,
    market: str,
    symbol: str,
    limit: int = 500,
    start_ms: int | None = None,
    retries: int = 3,
) -> pd.DataFrame:
    """
    Fetch recent 1m klines over REST (max 1500 bars per call).

    Retries on connection errors: Binance edges reset TLS connections often
    enough that a single failure would otherwise leave a symbol unseeded and
    silently blind for the whole session.
    """
    ep = endpoints(market)
    params = {"symbol": symbol, "interval": "1m", "limit": min(limit, 1500)}
    if start_ms is not None:
        params["startTime"] = start_ms
    url = ep["rest"] + ep["klines"]

    last: Exception | None = None
    for attempt in range(retries):
        try:
            async with session.get(url, params=params,
                                   timeout=aiohttp.ClientTimeout(total=30)) as r:
                r.raise_for_status()
                rows = await r.json()
            if not rows:
                return pd.DataFrame(columns=KEEP)
            df = pd.DataFrame(rows, columns=RAW_COLS[: len(rows[0])])
            return _normalise(df)
        except Exception as e:                                  # noqa: BLE001
            last = e
            if attempt < retries - 1:
                await asyncio.sleep(0.5 * 2 ** attempt)
    raise last if last else RuntimeError("kline fetch failed")


async def update_tail(market: str, symbols: list[str], concurrency: int = 8) -> None:
    """Top each stored symbol up with the last ~24h that the archives lack."""
    sem = asyncio.Semaphore(concurrency)
    async with aiohttp.ClientSession() as session:
        async def one(sym: str):
            async with sem:
                try:
                    df = await fetch_rest_klines(session, market, sym, limit=1500)
                except Exception as e:                      # noqa: BLE001
                    log.warning("tail failed %s: %s", sym, e)
                    return
            if not df.empty:
                _merge_to_store(market, sym, df)
        await asyncio.gather(*(one(s) for s in symbols))


# ── read side ───────────────────────────────────────────────────────────────

def load(market: str, symbol: str,
         start: datetime | None = None,
         end: datetime | None = None) -> pd.DataFrame:
    """Load one symbol from the store, optionally time-sliced."""
    path = store_path(market, symbol)
    if not path.exists():
        return pd.DataFrame(columns=KEEP)
    df = pd.read_parquet(path)
    if start is not None:
        df = df[df["ts"] >= int(start.timestamp() * 1000)]
    if end is not None:
        df = df[df["ts"] <= int(end.timestamp() * 1000)]
    return df.sort_values("ts").reset_index(drop=True)


def stored_symbols(market: str) -> list[str]:
    d = DATA_DIR / "klines" / market
    if not d.exists():
        return []
    return sorted(p.name.replace("-1m.parquet", "") for p in d.glob("*-1m.parquet"))


def to_dt(ts_ms: int | np.integer) -> datetime:
    return datetime.fromtimestamp(int(ts_ms) / 1000, tz=timezone.utc)


def _atomic_parquet(df, path: Path) -> None:
    """
    Write via a temp file + rename.

    A direct to_parquet truncates the target first, so any concurrent reader
    sees a 0-byte file and pyarrow raises. Rename is atomic on POSIX, so a
    reader gets either the old file or the new one, never a partial one.
    """
    tmp = path.with_suffix(path.suffix + f".tmp{os.getpid()}")
    df.to_parquet(tmp, index=False)
    os.replace(tmp, path)
