"""
Reliability helpers for the live app: shutdown flush, hourly tail snapshots,
restore on start (RESEARCH.md §6 item 6).

Why. Bars arrive on websockets into an in-memory tail and reach the parquet
store once a day (00:20 UTC). A restart in between dropped up to two days of
tail; the gap fills re-fetch from REST, which covers Binance (32 d) and the
venues (8 d, Hyperliquid ~3.5 d) when the REST calls succeed -- and on
2026-10-08 the store silently sat 48 h behind while every flush logged success.
Three cheap guards:

  flush_all      on SIGTERM/SIGINT: every venue's tail into its store (bars
                 before the current minute), research rows to disk;
  snapshot_tails hourly: each venue's whole tail into one small parquet
                 (data/klines/tail/<venue>.parquet) -- no store rewrite;
  restore_tails  on start, before the gap fills: load those snapshots back
                 into the tails, so REST only has to cover the downtime.
"""
from __future__ import annotations

import asyncio
import logging

import pandas as pd

from vss.config import DATA_DIR

from .common import COLS, DAY_MS, MIN, now_ms

log = logging.getLogger("live.ops")
TAIL_DIR = DATA_DIR / "klines" / "tail"


def _atomic(df: pd.DataFrame, path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    df.to_parquet(tmp, index=False)
    tmp.rename(path)


def snapshot_tails(engine) -> dict[str, int]:
    """Write each venue's in-memory tail to data/klines/tail/<venue>.parquet. Returns rows per venue."""
    out = {}
    for v, det in engine.detectors.items():
        with det.bars.lock:
            rows = [(sym, *r) for sym, d in det.bars.tail.items() for r in d.values()]
        df = pd.DataFrame(rows, columns=["symbol", *COLS])
        _atomic(df, TAIL_DIR / f"{v}.parquet")
        out[v] = len(df)
    log.info("tail snapshot: %s", ", ".join(f"{v} {n:,}" for v, n in out.items()))
    return out


def restore_tails(engine, max_age_ms: int = 3 * DAY_MS) -> dict[str, int]:
    """Load the last snapshots back into the tails (rows newer than max_age only). Returns rows per venue."""
    out = {}
    cutoff = now_ms() - max_age_ms
    for v, det in engine.detectors.items():
        p = TAIL_DIR / f"{v}.parquet"
        if not p.exists():
            continue
        try:
            df = pd.read_parquet(p)
        except Exception as e:                                  # noqa: BLE001
            log.warning("unreadable tail snapshot %s: %s", p, e)
            continue
        df = df[df.ts >= cutoff]
        syms = set(det.symbols) if getattr(det, "symbols", None) else None
        n = 0
        for row in df.itertuples(index=False):
            if syms is not None and row.symbol not in syms:
                continue
            det.bars.add(row.symbol, tuple(row[1:]))
            n += 1
        out[v] = n
    if out:
        log.info("tail restored: %s", ", ".join(f"{v} {n:,}" for v, n in out.items()))
    return out


def flush_all(engine, research=None) -> dict[str, int]:
    """Everything before the current minute into the stores; research rows to disk; fresh snapshot."""
    from .engine import binance_flush
    cut = now_ms() // MIN * MIN
    out = {}
    for v, det in engine.detectors.items():
        try:
            if v == "binance":
                out[v] = binance_flush(det, cut=cut)
            else:
                out[v] = det.bars.flush(cut)
        except Exception:                                       # noqa: BLE001
            log.exception("shutdown flush %s failed", v)
    if research is not None:
        try:
            research.sink.flush()
        except Exception:                                       # noqa: BLE001
            log.exception("shutdown research flush failed")
    try:
        snapshot_tails(engine)
    except Exception:                                           # noqa: BLE001
        log.exception("shutdown snapshot failed")
    log.info("shutdown flush done: %s", out)
    return out


async def snapshot_loop(engine, every_s: int = 3600):
    while True:
        await asyncio.sleep(every_s)
        try:
            await asyncio.get_running_loop().run_in_executor(None, snapshot_tails, engine)
        except Exception:                                       # noqa: BLE001
            log.exception("tail snapshot failed")
