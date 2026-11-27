"""
Whale and swarm features from trade-level data.

1m candles hide the thing that matters. Two bars with identical volume can be
one $400k print from a single actor, or 900 retail clips adding up to the same
number — and those are opposite situations. `aggTrades` is archived daily and
monthly at data.binance.vision, so this is testable on history rather than
something to start recording and wait for.

    futures/um/monthly/aggTrades/{SYM}/{SYM}-aggTrades-{YYYY-MM}.zip
    futures/um/daily/aggTrades/{SYM}/{SYM}-aggTrades-{YYYY-MM-DD}.zip

Columns: agg_trade_id, price, quantity, first_trade_id, last_trade_id,
         transact_time, is_buyer_maker

`is_buyer_maker=false` means the BUYER was the aggressor (lifted the offer);
true means the seller hit the bid. That is the directional read, and it is the
only place aggression is visible at all.

Two distinct ideas, deliberately separated:

  WHALE  — concentration. A few very large prints dominating the flow.
           Measured by the share of volume in the top trades, and by how big
           the largest single print is against the day's typical trade.

  SWARM  — breadth. Many independent aggressive buyers arriving at once.
           Measured by trade count, the rate of distinct aggressive prints, and
           how evenly volume is spread (a high count with low concentration).

They can point opposite ways: a single whale accumulating is not the same event
as a retail stampede, and lumping both into "volume" is what makes a volume
spike uninformative.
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

log = logging.getLogger("vss.whales")

AGG_COLS = ["agg_trade_id", "price", "quantity", "first_trade_id",
            "last_trade_id", "transact_time", "is_buyer_maker"]


def cache_path(market: str, symbol: str, day: date) -> Path:
    return (DATA_DIR / "aggtrades" / market / symbol
            / f"{day.strftime('%Y-%m-%d')}.parquet")


def _url(market: str, symbol: str, day: date) -> str:
    base = endpoints(market)["vision"]
    return (f"{base}/daily/aggTrades/{symbol}/"
            f"{symbol}-aggTrades-{day.strftime('%Y-%m-%d')}.zip")


def _parse(raw: bytes) -> pd.DataFrame:
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        with zf.open(zf.namelist()[0]) as fh:
            df = pd.read_csv(fh)
    if df.empty:
        return df
    if "price" not in df.columns:                 # header-less variant
        df.columns = AGG_COLS[: len(df.columns)]
    df["price"] = pd.to_numeric(df["price"], errors="coerce")
    df["quantity"] = pd.to_numeric(df["quantity"], errors="coerce")
    df["transact_time"] = pd.to_numeric(df["transact_time"], errors="coerce")
    df["is_buyer_maker"] = df["is_buyer_maker"].astype(str).str.lower().eq("true")
    df = df.dropna(subset=["price", "quantity", "transact_time"])
    # timestamps switched to microseconds in some 2025+ archives
    if len(df) and df["transact_time"].iloc[0] > 1e14:
        df["transact_time"] = df["transact_time"] // 1000
    df["usd"] = df["price"] * df["quantity"]
    return df


async def fetch_day(session, market: str, symbol: str, day: date,
                    sem, use_cache: bool = True) -> pd.DataFrame:
    path = cache_path(market, symbol, day)
    if use_cache and path.exists():
        try:
            return pd.read_parquet(path)
        except Exception:                                       # noqa: BLE001
            pass
    for attempt in range(3):
        async with sem:
            try:
                async with session.get(_url(market, symbol, day),
                                       timeout=aiohttp.ClientTimeout(total=240)) as r:
                    if r.status == 404:
                        return pd.DataFrame()
                    r.raise_for_status()
                    raw = await r.read()
                break
            except Exception:                                   # noqa: BLE001
                if attempt == 2:
                    return pd.DataFrame()
        await asyncio.sleep(1.0 * 2 ** attempt)
    try:
        df = _parse(raw)
    except Exception as e:                                      # noqa: BLE001
        log.debug("bad aggTrades zip %s %s: %s", symbol, day, e)
        return pd.DataFrame()
    if use_cache and not df.empty:
        path.parent.mkdir(parents=True, exist_ok=True)
        df.to_parquet(path, index=False)
    return df


def features(trades: pd.DataFrame, spike_ts: int,
             window_min: int = 60) -> dict:
    """
    Whale/swarm features over the `window_min` minutes ENDING at the spike.

    The window ends at the spike bar so nothing after the decision point leaks
    in. Everything is a ratio or a share, so it is comparable across coins of
    very different size — which is what a cross-sectional ranking needs.
    """
    if trades.empty:
        return {}
    lo = spike_ts - window_min * 60_000
    w = trades[(trades["transact_time"] >= lo) &
               (trades["transact_time"] <= spike_ts)]
    if len(w) < 20:
        return {}

    usd = w["usd"].to_numpy(float)
    total = usd.sum()
    if total <= 0:
        return {}
    aggressive_buy = ~w["is_buyer_maker"].to_numpy()      # buyer lifted the offer
    buy_usd = usd[aggressive_buy].sum()

    order = np.sort(usd)[::-1]
    n = len(order)
    top10 = order[: max(1, n // 10)].sum() / total
    top1 = order[: max(1, n // 100)].sum() / total

    # a "big" print is one that dwarfs this coin's own typical trade
    med = np.median(usd)
    big = usd[usd >= max(med * 50, 1_000)]
    minutes = max(window_min, 1)

    return {
        "wh_trades": int(n),
        "wh_trades_per_min": n / minutes,
        "wh_usd": float(total),
        "wh_buy_share": float(buy_usd / total),
        "wh_med_usd": float(med),
        "wh_max_usd": float(order[0]),
        "wh_max_vs_med": float(order[0] / med) if med > 0 else np.nan,
        # WHALE: how concentrated is the flow?
        "wh_top1pct_share": float(top1),
        "wh_top10pct_share": float(top10),
        "wh_big_count": int(len(big)),
        "wh_big_share": float(big.sum() / total),
        # SWARM: how broad is it?
        "wh_gini": float(_gini(order)),
        "wh_buy_trades_share": float(aggressive_buy.mean()),
    }


def _gini(sorted_desc: np.ndarray) -> float:
    """0 = every trade the same size, 1 = one trade is everything."""
    x = np.sort(sorted_desc)
    n = len(x)
    if n == 0 or x.sum() <= 0:
        return np.nan
    idx = np.arange(1, n + 1)
    return float((2 * (idx * x).sum()) / (n * x.sum()) - (n + 1) / n)


async def features_for_events(market: str, events: pd.DataFrame,
                              window_min: int = 60, concurrency: int = 6,
                              use_cache: bool = True) -> pd.DataFrame:
    """
    Compute whale/swarm features for a set of (symbol, ts) spike events.

    aggTrades is ~1MB compressed per symbol-day, so pulling the whole universe
    would be tens of GB. Pass a targeted event set — a case/control sample is
    the right shape here, not everything.
    """
    sem = asyncio.Semaphore(concurrency)
    rows: list[dict] = []
    conn = aiohttp.TCPConnector(limit=concurrency * 2)

    async with aiohttp.ClientSession(connector=conn) as session:
        async def one(rec):
            ts = int(rec["ts"])
            day = pd.to_datetime(ts, unit="ms", utc=True).date()
            frames = [await fetch_day(session, market, rec["symbol"], day,
                                      sem, use_cache)]
            # a window that starts before midnight needs the previous day too
            if pd.to_datetime(ts, unit="ms", utc=True).hour == 0:
                frames.append(await fetch_day(session, market, rec["symbol"],
                                              day - timedelta(days=1), sem,
                                              use_cache))
            frames = [f for f in frames if not f.empty]
            if not frames:
                return
            f = features(pd.concat(frames, ignore_index=True), ts, window_min)
            if f:
                rows.append({"symbol": rec["symbol"], "ts": ts, **f})

        batch = 24
        recs = events.to_dict("records")
        for i in range(0, len(recs), batch):
            await asyncio.gather(*(one(r) for r in recs[i:i + batch]))
            log.info("whale features: %d/%d events", min(i + batch, len(recs)),
                     len(recs))
    return pd.DataFrame(rows)
