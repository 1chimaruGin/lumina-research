"""
Start the live paper-trading app.

    ./live/run.sh start          then open http://localhost:8080
"""

from __future__ import annotations

import asyncio
import logging
import signal
import sys
from pathlib import Path

import aiohttp
from aiohttp import web

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from weekly_spikes import exclusion_set                        # noqa: E402

from . import binance                                          # noqa: E402
from .common import DAY_MS, MIN, now_ms, setup_logging         # noqa: E402
from .alerts import Alerter                                   # noqa: E402
from .engine import (POOL, Detector, Engine, binance_flush, grade_7d,   # noqa: E402
                     binance_gap_fill, minute_loop)
from .ops import flush_all, restore_tails, snapshot_loop        # noqa: E402
from .recorders import Research                                # noqa: E402
from .server import make_app                                   # noqa: E402
from .venues import OTHERS, Venues, binance_coin               # noqa: E402

log = logging.getLogger("live.main")
PORT = 8080


async def grade_loop(engine):
    """Refresh the 7-day watch every 10 minutes, inside the app so it can see
    today's bars."""
    await asyncio.sleep(180)
    while True:
        try:
            n = await asyncio.get_running_loop().run_in_executor(
                POOL, grade_7d, engine)
            engine.status["graded_7d"] = n
        except Exception:                                      # noqa: BLE001
            log.exception("7-day grading failed")
        await asyncio.sleep(600)


async def daily(engine):
    while True:
        nxt = (now_ms()//DAY_MS + 1)*DAY_MS + 20*60_000        # 00:20 UTC
        await asyncio.sleep((nxt - now_ms())/1000)
        loop = asyncio.get_running_loop()
        try:                                                   # tidy yesterday's research
            import subprocess
            await loop.run_in_executor(POOL, lambda: subprocess.run(
                [sys.executable, str(Path(__file__).resolve().parent.parent / "tools_compact_research.py"),
                 "--keep-today"], capture_output=True, timeout=1800))
            import lake
            await loop.run_in_executor(POOL, lake.build)
        except Exception:                                      # noqa: BLE001
            log.exception("nightly research tidy-up failed")
        for v, det in engine.detectors.items():
            try:
                if v == "binance":
                    await loop.run_in_executor(POOL, binance_flush, det)
                else:
                    await loop.run_in_executor(POOL, det.bars.flush, now_ms() - 3*60*MIN)
            except Exception:                                  # noqa: BLE001
                log.exception("daily flush %s failed", v)


async def start_venue(engine, venues, v):
    det = engine.detectors[v]
    try:
        await venues.gap_fill(v)
        await asyncio.get_running_loop().run_in_executor(POOL, det.load_pool)
        det.ready = True
        await det.backfill(7)
    except Exception:                                          # noqa: BLE001
        log.exception("%s start-up failed", v)


async def main():
    setup_logging()
    engine = Engine()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    research = None
    runner = web.AppRunner(make_app(engine))
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()
    log.info("page at http://localhost:%d", PORT)

    majors, stables = exclusion_set(50)
    excluded = {x.upper() for x in set(majors) | set(stables)}
    async with aiohttp.ClientSession(headers=binance.UA) as s:
        pacer = binance.Pacer()
        bsyms, engine.spot = await binance.universe(s, pacer, excluded)
        engine.detectors["binance"] = Detector(engine, "binance", bsyms,
                                               {x: binance_coin(x) for x in bsyms})
        venues = Venues(engine, excluded)
        await venues.load_listings(bsyms)
        for v in OTHERS:
            ids = list(venues.ids[v].values())
            if ids:
                engine.detectors[v] = Detector(engine, v, ids, venues.coin_of(v))
        engine.venues = venues
        await loop.run_in_executor(POOL, restore_tails, engine)   # last hour's bars back before the gap fills

        tasks = [asyncio.create_task(binance.stream_klines(bsyms, _binance_on_bar(engine), engine.status)),
                 asyncio.create_task(minute_loop(engine)),
                 asyncio.create_task(daily(engine)),
                 asyncio.create_task(snapshot_loop(engine)),
                 asyncio.create_task(grade_loop(engine))]
        tasks += [asyncio.create_task(t) for t in venues.streams()]
        try:
            research = Research(engine, venues)
            tasks += [asyncio.create_task(t) for t in research.tasks()]
            engine.spike_hooks.append(research.on_spike)
        except Exception:                                      # noqa: BLE001
            log.exception("research recorders failed to start")

        # registered separately from research: an alerter that cannot start
        # must not take the recorders down with it, or the reverse
        try:
            engine.spike_hooks.append(Alerter(engine).on_spike)
        except Exception:                                      # noqa: BLE001
            log.exception("telegram alerter failed to start")

        engine.model_for(now_ms())
        # other exchanges catch up in parallel while Binance does its own
        others = [asyncio.create_task(start_venue(engine, venues, v)) for v in OTHERS if v in engine.detectors]
        det = engine.detectors["binance"]
        await binance_gap_fill(det, s, pacer)
        await asyncio.get_running_loop().run_in_executor(POOL, det.load_pool)
        det.ready = True
        await det.backfill(7)
        await asyncio.gather(*others)
        tasks.append(asyncio.create_task(venues.fill_loop()))
        gather = asyncio.gather(*tasks)
        stopper = asyncio.create_task(stop.wait())
        done, _ = await asyncio.wait({gather, stopper}, return_when=asyncio.FIRST_COMPLETED)
        if stopper in done:                                    # SIGTERM / SIGINT: write everything first
            log.info("shutdown signal received; flushing tails and research rows")
            await loop.run_in_executor(POOL, flush_all, engine, research)
            gather.cancel()
            try:
                await gather
            except (asyncio.CancelledError, Exception):        # noqa: BLE001
                pass
            log.info("clean shutdown")


def _binance_on_bar(engine):
    async def on_bar(sym, row):
        engine.detectors["binance"].bars.add(sym, row)
    return on_bar


if __name__ == "__main__":
    asyncio.run(main())
