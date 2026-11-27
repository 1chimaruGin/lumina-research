"""Telegram alert rules. Run: python -m live.test_alerts

Covers what costs money to get wrong: the band cut, the venue filter, the
cross-exchange de-duplication, and the guarantee that a failing alert never
propagates into the minute loop.
"""
from __future__ import annotations

import asyncio
import sqlite3
import sys

from live import alerts
from live.alerts import Alerter, band_for

T0 = 1_790_000_000_000
FAILS: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"  ok   {name}")
    else:
        FAILS.append(name)
        print(f"  FAIL {name} {detail}")


class FakeBars:
    def __init__(self, bars=None): self.b = bars or {}
    def minute(self, sym, ts): return self.b.get((sym, int(ts)))


class FakeDet:
    def __init__(self, bars): self.bars = bars


class FakeEngine:
    def __init__(self):
        self.detectors = {}
        self.db = sqlite3.connect(":memory:", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(
            "create table spikes(venue text, symbol text, coin text, ts integer,"
            " pct_live real, pct real, score_big real, r5 real, r1 real, qv real,"
            " tier2 text);")

    def bar(self, venue, symbol, ts, o, h, l, c):
        d = self.detectors.setdefault(venue, FakeDet(FakeBars()))
        d.bars.b[(symbol, int(ts))] = (ts, o, h, l, c, 0, 0)

    def add(self, venue, symbol, coin, ts, score, r5=90, r1=84, qv=5e5):
        self.db.execute("insert into spikes values(?,?,?,?,?,?,?,?,?,?,?)",
                        (venue, symbol, coin, ts, score, score, 0.3, r5, r1, qv, None))
        self.db.commit()


def make():
    alerts.creds = lambda: None            # never touch the network in tests
    a = Alerter(FakeEngine())
    # creds() is stubbed out, so the real Alerter would take its log-only
    # branch and never reach send(). Force the enabled path on, because the
    # send path is the thing under test; `send` itself is captured below.
    a.enabled = True
    a.sent = []

    async def cap(text):
        a.sent.append(text)
        return True
    a.send = cap
    return a


def run():
    print("band boundaries")
    check("0.95 -> TOP 5%", band_for(0.95)[0] == "TOP 5%")
    check("0.949 -> HIGH", band_for(0.949)[0] == "HIGH")
    check("0.90 -> HIGH", band_for(0.90)[0] == "HIGH")
    check("0.899 -> WATCH", band_for(0.899)[0] == "WATCH")
    check("0.85 -> WATCH", band_for(0.85)[0] == "WATCH")
    check("0.8499 -> none", band_for(0.8499) is None)
    check("0.0 -> none", band_for(0.0) is None)

    print("threshold")
    a = make(); a.e.add("binance", "FOOUSDT", "FOO", T0, 0.84)
    asyncio.run(a.on_spike("binance", "FOOUSDT", T0))
    check("0.84 stays silent", a.sent == [], str(a.sent))

    a = make(); a.e.add("binance", "FOOUSDT", "FOO", T0, 0.97)
    asyncio.run(a.on_spike("binance", "FOOUSDT", T0))
    check("0.97 alerts", len(a.sent) == 1)
    body = a.sent[0] if a.sent else ""
    check("message names band, coin, score",
          all(x in body for x in ("TOP 5%", "FOO", "0.97")))
    check("numbers are in a monospace block", "<pre>" in body and "</pre>" in body)
    check("band history line present", "Band history" in body)
    check("volume is human-readable", "$500K" in body, body)
    check("no raw None leaks into the text", "None" not in body)

    print("price")
    from live.alerts import Alerter as _A
    check("px large", _A.px(84558.8) == "84,558.80", _A.px(84558.8))
    check("px unit", _A.px(2.6435) == "2.6435", _A.px(2.6435))
    check("px small", _A.px(0.06428) == "0.06428", _A.px(0.06428))
    check("px tiny, no sci notation", _A.px(0.00000123) == "0.00000123", _A.px(0.00000123))
    check("px none", _A.px(None) == "-")
    check("px zero", _A.px(0) == "-")

    a = make()
    a.e.add("binance", "FOOUSDT", "FOO", T0, 0.97)
    a.e.bar("binance", "FOOUSDT", T0, 0.0612, 0.0638, 0.0610, 0.06428)
    asyncio.run(a.on_spike("binance", "FOOUSDT", T0))
    body = a.sent[0] if a.sent else ""
    check("price is in the message", "0.06428" in body, body)
    check("range is in the message", "0.06100 - 0.06380" in body, body)
    check("range ends share one precision",
          len(_A.px_pair(0.0610, 0.0638).split(" - ")[0].split(".")[1])
          == len(_A.px_pair(0.0610, 0.0638).split(" - ")[1].split(".")[1]))
    check("in-bar move shown", "+5.0%" in body, body)

    a = make()                      # no bar available: must not crash or lie
    a.e.add("binance", "BARLESSUSDT", "BARLESS", T0, 0.97)
    asyncio.run(a.on_spike("binance", "BARLESSUSDT", T0))
    check("missing bar degrades gracefully", len(a.sent) == 1 and "price" not in a.sent[0],
          a.sent[0] if a.sent else "nothing sent")

    print("venue filter")
    for v, want in (("binance", 1), ("aster", 0), ("hyperliquid", 0),
                    ("bybit", 0), ("okx", 0)):
        a = make(); a.e.add(v, "FOOUSDT", "FOO", T0, 0.97)
        asyncio.run(a.on_spike(v, "FOOUSDT", T0))
        check(f"{v} -> {want} alert(s)", len(a.sent) == want)

    print("de-duplication")
    a = make()
    trio = (("binance", "CASHCATUSDT"), ("hyperliquid", "CASHCAT"), ("aster", "CASHCATUSDT"))
    for v, sym in trio:
        a.e.add(v, sym, "CASHCAT", T0, 0.99)
    for v, sym in trio:
        asyncio.run(a.on_spike(v, sym, T0))
    check("one event across venues -> 1 alert", len(a.sent) == 1, f"got {len(a.sent)}")
    check("non-binance venues named as corroboration",
          len(a.sent) == 1 and "also spiking on" in a.sent[0], a.sent[0] if a.sent else "")

    a = make()
    a.e.add("binance", "DUPUSDT", "DUP", T0, 0.97)
    a.e.add("binance", "DUPUSDT", "DUP", T0 + 60_000, 0.97)
    asyncio.run(a.on_spike("binance", "DUPUSDT", T0))
    asyncio.run(a.on_spike("binance", "DUPUSDT", T0 + 60_000))
    check("same coin twice on binance inside the window -> 1 alert",
          len(a.sent) == 1, f"got {len(a.sent)}")

    a = make(); later = T0 + (alerts.DEDUP_MIN + 5)*60_000
    a.e.add("binance", "FOOUSDT", "FOO", T0, 0.97)
    a.e.add("binance", "FOOUSDT", "FOO", later, 0.97)
    asyncio.run(a.on_spike("binance", "FOOUSDT", T0))
    asyncio.run(a.on_spike("binance", "FOOUSDT", later))
    check("same coin past the window alerts again", len(a.sent) == 2, f"got {len(a.sent)}")

    a = make()
    a.e.add("binance", "FOOUSDT", "FOO", T0, 0.97)
    a.e.add("binance", "FOOUSDT", "FOO", T0 + 60_000, 0.97)
    seen = []

    async def slow(text):
        seen.append(a.recently_alerted("FOO", T0))
        return True
    a.send = slow
    asyncio.run(a.on_spike("binance", "FOOUSDT", T0))
    check("claim is written before the network call", seen == [True], str(seen))
    asyncio.run(a.on_spike("binance", "FOOUSDT", T0 + 60_000))
    check("second spike suppressed behind a slow send", len(seen) == 1)

    print("robustness")
    a = make()
    asyncio.run(a.on_spike("binance", "NOPEUSDT", T0))
    check("missing row is silent", a.sent == [])

    a = make(); a.e.add("binance", "FOOUSDT", "FOO", T0, None)
    asyncio.run(a.on_spike("binance", "FOOUSDT", T0))
    check("null score is silent", a.sent == [])

    a = make(); a.e.add("binance", "FOOUSDT", "FOO", T0, 0.97)

    async def boom(text):
        raise RuntimeError("telegram down")
    a.send = boom
    try:
        asyncio.run(a.on_spike("binance", "FOOUSDT", T0))
        check("send failure never raises", True)
    except Exception as e:                                      # noqa: BLE001
        check("send failure never raises", False, repr(e))

    a = make(); a.e.add("binance", "<b>X</b>USDT", "<b>X</b>", T0, 0.97)
    asyncio.run(a.on_spike("binance", "<b>X</b>USDT", T0))
    body = a.sent[0] if a.sent else ""
    check("html in a symbol is escaped", "&lt;b&gt;X&lt;/b&gt;" in body)
    check("no raw tag survives from the symbol",
          "<b>X</b>" not in body.replace("<b>TOP 5%</b>", ""))

    print()
    if FAILS:
        print(f"{len(FAILS)} FAILED: {', '.join(FAILS)}")
        return 1
    print("all alert tests pass")
    return 0


if __name__ == "__main__":
    sys.exit(run())
