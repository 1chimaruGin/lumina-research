"""Dashboard work stays off the event loop: movers are served from the last result
while a refresh runs in the background, and only the very first call waits."""
import asyncio
import threading
import time

from live import server


def test_movers_cached_serves_stale_while_refreshing(monkeypatch):
    calls, gate = [], threading.Event()

    def slow_movers(engine, hours):
        calls.append(hours)
        if len(calls) > 1:
            gate.wait(5)
        return [{"coin": f"C{len(calls)}", "ret": 0.1}]

    monkeypatch.setattr(server, "movers", slow_movers)
    server._MOVERS.clear()

    async def run():
        first = await server.movers_cached(None, 24)            # nothing cached: waits
        assert first[0]["coin"] == "C1"
        server._MOVERS[24]["ts"] = 0                            # make it stale
        t0 = time.monotonic()
        stale = await server.movers_cached(None, 24)            # answers at once, refresh in background
        assert time.monotonic() - t0 < 0.5 and stale[0]["coin"] == "C1"
        await asyncio.sleep(0.1)                                # let the background job start
        again = await server.movers_cached(None, 24)            # a refresh is running: no second job
        assert again[0]["coin"] == "C1" and len(calls) == 2
        gate.set()
        await server._MOVERS[24]["job"]
        fresh = await server.movers_cached(None, 24)
        assert fresh[0]["coin"] == "C2"

    asyncio.run(run())


def test_movers_cached_is_per_window(monkeypatch):
    monkeypatch.setattr(server, "movers", lambda engine, hours: [{"coin": str(hours)}])
    server._MOVERS.clear()

    async def run():
        assert (await server.movers_cached(None, 24))[0]["coin"] == "24"
        assert (await server.movers_cached(None, 168))[0]["coin"] == "168"

    asyncio.run(run())


def test_loop_stays_responsive_during_slow_movers(monkeypatch):
    def slow(engine, hours):
        time.sleep(1.0)                                         # releases the GIL, like the parquet reads
        return []

    monkeypatch.setattr(server, "movers", slow)
    server._MOVERS.clear()

    async def run():
        job = asyncio.ensure_future(server.movers_cached(None, 24))
        t0 = time.monotonic()
        await asyncio.sleep(0.05)
        assert time.monotonic() - t0 < 0.3                       # the loop was not blocked
        await job

    asyncio.run(run())
