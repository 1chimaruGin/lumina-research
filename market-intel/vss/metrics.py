"""
Open interest and positioning history from the daily archive.

CORRECTION to an earlier assumption in this project: `/futures/data/openInterestHist`
is capped at 30 days, and I concluded from that OI history was unrecoverable and
had to be recorded live from now on. That was wrong. The daily archive at
data.binance.vision carries the whole history at 5-minute resolution, free:

    futures/um/daily/metrics/{SYM}/{SYM}-metrics-{YYYY-MM-DD}.zip

Columns:
    create_time, symbol, sum_open_interest, sum_open_interest_value,
    count_toptrader_long_short_ratio, sum_toptrader_long_short_ratio,
    count_long_short_ratio, sum_taker_long_short_vol_ratio

So positioning can be tested as a ranking feature on 180 days of past spikes
today, rather than after months of recording. The live recorder is still useful
for finer-than-5-minute resolution and for liquidations, which are archived
nowhere — but it is no longer urgent.

There is no monthly roll-up for metrics (404), so this is one small request per
symbol-day. The files are ~11KB, so the cost is request count, not bandwidth.
"""

from __future__ import annotations

import asyncio
import io
import logging
import os
import zipfile
from datetime import date, timedelta
from pathlib import Path

import aiohttp
import pandas as pd

from .config import DATA_DIR, endpoints

log = logging.getLogger("vss.metrics")

COLS = [
    "create_time", "symbol", "sum_open_interest", "sum_open_interest_value",
    "count_toptrader_long_short_ratio", "sum_toptrader_long_short_ratio",
    "count_long_short_ratio", "sum_taker_long_short_vol_ratio",
]
KEEP = [
    "ts", "oi", "oi_usd", "top_pos_ratio", "top_acct_ratio",
    "global_acct_ratio", "taker_ratio",
]


def store_path(market: str, symbol: str) -> Path:
    return DATA_DIR / "metrics" / market / f"{symbol}-metrics.parquet"


def _url(market: str, symbol: str, day: date) -> str:
    base = endpoints(market)["vision"]
    return (f"{base}/daily/metrics/{symbol}/"
            f"{symbol}-metrics-{day.strftime('%Y-%m-%d')}.zip")


def _parse(raw: bytes) -> pd.DataFrame:
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        with zf.open(zf.namelist()[0]) as fh:
            df = pd.read_csv(fh)
    if df.empty:
        return pd.DataFrame(columns=KEEP)
    if "create_time" not in df.columns:          # header-less variant
        df.columns = COLS[: len(df.columns)]

    out = pd.DataFrame({
        "ts": (pd.to_datetime(df["create_time"], utc=True, errors="coerce")
               .astype("int64") // 10 ** 6),
        "oi": pd.to_numeric(df.get("sum_open_interest"), errors="coerce"),
        "oi_usd": pd.to_numeric(df.get("sum_open_interest_value"), errors="coerce"),
        "top_pos_ratio": pd.to_numeric(
            df.get("sum_toptrader_long_short_ratio"), errors="coerce"),
        "top_acct_ratio": pd.to_numeric(
            df.get("count_toptrader_long_short_ratio"), errors="coerce"),
        "global_acct_ratio": pd.to_numeric(
            df.get("count_long_short_ratio"), errors="coerce"),
        "taker_ratio": pd.to_numeric(
            df.get("sum_taker_long_short_vol_ratio"), errors="coerce"),
    })
    return out.dropna(subset=["ts"])


async def _fetch(session, url, sem, retries: int = 3) -> bytes | None:
    for attempt in range(retries):
        async with sem:
            try:
                async with session.get(
                        url, timeout=aiohttp.ClientTimeout(total=60)) as r:
                    if r.status == 404:
                        return None          # symbol not listed that day
                    r.raise_for_status()
                    return await r.read()
            except Exception:                                   # noqa: BLE001
                if attempt == retries - 1:
                    return None
        await asyncio.sleep(0.4 * 2 ** attempt)
    return None


async def download_symbol(session, market: str, symbol: str, start: date,
                          end: date, sem) -> int:
    days, cur = [], start
    while cur <= end:
        days.append(cur)
        cur += timedelta(days=1)

    frames: list[pd.DataFrame] = []

    async def one(d: date):
        raw = await _fetch(session, _url(market, symbol, d), sem)
        if raw:
            try:
                f = _parse(raw)
                if not f.empty:
                    frames.append(f)
            except Exception as e:                              # noqa: BLE001
                log.debug("bad metrics zip %s %s: %s", symbol, d, e)

    await asyncio.gather(*(one(d) for d in days))
    if not frames:
        return 0

    df = (pd.concat(frames, ignore_index=True)
            .drop_duplicates(subset="ts", keep="last")
            .sort_values("ts").reset_index(drop=True))
    path = store_path(market, symbol)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        try:
            df = (pd.concat([pd.read_parquet(path), df], ignore_index=True)
                    .drop_duplicates(subset="ts", keep="last")
                    .sort_values("ts").reset_index(drop=True))
        except Exception:                                       # noqa: BLE001
            pass
    _atomic_parquet(df, path)
    return len(df)


async def download_many(market: str, symbols: list[str], start: date, end: date,
                        concurrency: int = 32) -> dict[str, int]:
    sem = asyncio.Semaphore(concurrency)
    out: dict[str, int] = {}
    conn = aiohttp.TCPConnector(limit=concurrency * 2)
    async with aiohttp.ClientSession(connector=conn) as session:
        for i, sym in enumerate(symbols, 1):
            try:
                n = await download_symbol(session, market, sym, start, end, sem)
            except Exception as e:                              # noqa: BLE001
                log.warning("metrics %s failed: %s", sym, e)
                n = 0
            out[sym] = n
            log.info("[%d/%d] %-16s %7d rows", i, len(symbols), sym, n)
    return out


def load(market: str, symbol: str) -> pd.DataFrame:
    path = store_path(market, symbol)
    if not path.exists():
        return pd.DataFrame(columns=KEEP)
    return pd.read_parquet(path).sort_values("ts").reset_index(drop=True)


def stored_symbols(market: str) -> list[str]:
    d = DATA_DIR / "metrics" / market
    if not d.exists():
        return []
    return sorted(p.name.replace("-metrics.parquet", "")
                  for p in d.glob("*-metrics.parquet"))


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
