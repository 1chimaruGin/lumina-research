#!/usr/bin/env python3
"""
Listing-announcement monitor — the one pump channel that is actually reliable.

    python monitor_listings.py
    python monitor_listings.py --venues upbit,bithumb,binance --interval 1.0
    python monitor_listings.py --webhook http://localhost:8000/api/strategy/listing

Why this and not a chart signal: a volume spike is coincident — the volume has
already printed by the time you see it. A listing announcement is genuinely
*leading*: the exchange states its intention before the buying happens. An Upbit
KRW listing routinely moves the token 20-100% within minutes, and the same token
moves on Binance perps at the same moment. That makes it the only channel where
a very high hit rate is realistic — the difficulty is latency, not prediction.

Two detection paths per venue, because they fail differently:
  * announcement feed — earliest signal, but the text must be parsed
  * market-list diff  — unambiguous and language-independent, but fires slightly
                        later, when the pair actually opens

Running both means a title format change cannot blind the monitor, and the diff
acts as confirmation of the parse.

No API key is needed for any venue here. All endpoints are public.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import re
import sys
import time
from pathlib import Path

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parent))

from vss.alerts import ConsoleSink, Fanout, JsonlSink, TelegramSink, WebhookSink  # noqa: E402
from vss.config import DATA_DIR, OUT_DIR                                          # noqa: E402

log = logging.getLogger("vss.listings")
STATE = DATA_DIR / "listing_state.json"

UA = {"User-Agent": "Mozilla/5.0"}

# tickers that appear in parentheses but are not the asset
NOT_TICKERS = {"KRW", "BTC", "USDT", "USD", "BNB", "ETH", "NFT", "API", "CEO"}

VENUES = {
    "upbit": {
        "markets": "https://api.upbit.com/v1/market/all",
        "notices": "https://api-manager.upbit.com/api/v1/announcements"
                   "?os=web&page=1&per_page=20&category=trade",
    },
    "bithumb": {
        "markets": "https://api.bithumb.com/v1/market/all",
        "notices": None,
    },
    "binance": {
        "markets": None,
        "notices": "https://www.binance.com/bapi/composite/v1/public/cms/article/"
                   "list/query?type=1&catalogId=48&pageNo=1&pageSize=20",
    },
}


def extract_tickers(title: str) -> list[str]:
    """Pull candidate tickers out of an announcement title."""
    out = []
    for m in re.findall(r"[(\[]([A-Z0-9]{2,12})[)\]]", title):
        if m not in NOT_TICKERS and not m.isdigit():
            out.append(m)
    # Binance titles: "Binance Will List Foo (FOO)" / "... Adds FOO/USDT"
    for m in re.findall(r"\b([A-Z0-9]{2,12})/(?:USDT|USDC|BTC)\b", title):
        if m not in NOT_TICKERS:
            out.append(m)
    # Binance futures: "Will Launch GIGADEVUSDT USDS-Margined Perpetual Contract"
    for m in re.findall(r"\b([A-Z0-9]{2,12})USDT\b", title):
        if m not in NOT_TICKERS:
            out.append(m)
    seen, uniq = set(), []
    for t in out:
        if t not in seen:
            seen.add(t)
            uniq.append(t)
    return uniq


def is_listing(title: str) -> bool:
    t = title.lower()
    kr = ("신규 거래지원" in title or "거래지원 개시" in title
          or "마켓 추가" in title or "신규 상장" in title)
    en = any(k in t for k in ("will list", "will add", "new listing",
                             "listing of", "adds ", "seed tag", "will launch"))
    return kr or en


class ListingMonitor:
    def __init__(self, venues: list[str], sink, interval: float = 1.5,
                 notice_interval: float = 3.0, perp_symbols: set[str] | None = None):
        self.venues = venues
        self.sink = sink
        self.interval = interval
        self.notice_interval = notice_interval
        self.perp = perp_symbols or set()
        self.markets: dict[str, set[str]] = {}
        self.seen_notices: dict[str, set[str]] = {}
        self.warm: dict[str, bool] = {}
        self.stats = {"polls": 0, "alerts": 0, "errors": 0}
        self._load()

    def _load(self) -> None:
        if STATE.exists():
            try:
                raw = json.loads(STATE.read_text())
                self.markets = {k: set(v) for k, v in raw.get("markets", {}).items()}
                self.seen_notices = {k: set(v) for k, v in
                                     raw.get("notices", {}).items()}
                self.warm = {k: True for k in self.markets}
                log.info("restored state for %s", ", ".join(self.markets) or "nothing")
            except Exception as e:                              # noqa: BLE001
                log.warning("could not restore state: %s", e)

    def _save(self) -> None:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps({
            "markets": {k: sorted(v) for k, v in self.markets.items()},
            "notices": {k: sorted(v)[-500:] for k, v in self.seen_notices.items()},
        }))

    async def _json(self, session, url):
        try:
            async with session.get(url, headers=UA,
                                   timeout=aiohttp.ClientTimeout(total=15)) as r:
                r.raise_for_status()
                return await r.json(content_type=None)
        except Exception as e:                                  # noqa: BLE001
            self.stats["errors"] += 1
            log.debug("fetch %s: %s", url, e)
            return None

    async def _emit(self, venue: str, kind: str, tickers: list[str],
                    title: str, extra: dict | None = None) -> None:
        for t in tickers:
            perp = f"{t}USDT"
            rec = {
                "symbol": perp, "base": t, "venue": venue, "kind": kind,
                "title": title, "ts": int(time.time() * 1000),
                "detected_ts": int(time.time() * 1000),
                "tradable_on_binance_perp": perp in self.perp,
                "price": 0.0, "ma_ratio": 0.0, "prev_ratio": 0.0,
                "spike_quote_vol": 0.0, "base_ma": 0.0,
                "phase": f"{venue}:{kind}", "elapsed_s": 0.0,
                **(extra or {}),
            }
            self.stats["alerts"] += 1
            mark = "TRADABLE" if rec["tradable_on_binance_perp"] else "no binance perp"
            print(f"\n{'🚨' * 3}  {venue.upper()} {kind.upper()}: {t}  [{mark}]\n"
                  f"    {title}\n", flush=True)
            await self.sink.send(rec)

    async def _poll_markets(self, session, venue: str) -> None:
        url = VENUES[venue]["markets"]
        if not url:
            return
        while True:
            t0 = time.time()
            data = await self._json(session, url)
            if data:
                cur = {row["market"] for row in data if "market" in row}
                prev = self.markets.get(venue)
                if prev is None or not self.warm.get(venue):
                    self.markets[venue] = cur
                    self.warm[venue] = True
                    log.info("[%s] baseline: %d markets", venue, len(cur))
                    self._save()
                else:
                    new = cur - prev
                    if new:
                        self.markets[venue] = cur
                        self._save()
                        bases = sorted({m.split("-")[-1] for m in new})
                        await self._emit(venue, "market_open", bases,
                                         f"new market(s): {', '.join(sorted(new))}")
                self.stats["polls"] += 1
            await asyncio.sleep(max(self.interval - (time.time() - t0), 0.2))

    async def _poll_notices(self, session, venue: str) -> None:
        url = VENUES[venue]["notices"]
        if not url:
            return
        while True:
            t0 = time.time()
            data = await self._json(session, url)
            items = []
            if isinstance(data, dict):
                d = data.get("data") or {}
                items = (d.get("notices") or d.get("list")
                         or (d.get("catalogs", [{}])[0].get("articles") if
                             isinstance(d.get("catalogs"), list) else None) or [])
            if items:
                seen = self.seen_notices.setdefault(venue, set())
                first = not seen
                for it in items:
                    key = str(it.get("id") or it.get("uuid") or it.get("code")
                              or it.get("title"))
                    title = str(it.get("title") or "")
                    if key in seen:
                        continue
                    seen.add(key)
                    if first:
                        continue          # don't alert the whole backlog on boot
                    if is_listing(title):
                        tk = extract_tickers(title)
                        if tk:
                            await self._emit(venue, "announcement", tk, title)
                if first:
                    log.info("[%s] baseline: %d notices", venue, len(seen))
                self._save()
                self.stats["polls"] += 1
            await asyncio.sleep(max(self.notice_interval - (time.time() - t0), 0.5))

    async def _heartbeat(self) -> None:
        while True:
            await asyncio.sleep(120)
            log.info("polls=%d alerts=%d errors=%d | tracking %s",
                     self.stats["polls"], self.stats["alerts"],
                     self.stats["errors"],
                     ", ".join(f"{k}:{len(v)}" for k, v in self.markets.items()))

    async def run(self) -> None:
        log.info("monitoring %s (markets every %.1fs, notices every %.1fs)",
                 ", ".join(self.venues), self.interval, self.notice_interval)
        log.info("%d binance perps known — alerts are tagged tradable/not",
                 len(self.perp))
        async with aiohttp.ClientSession() as session:
            tasks = [asyncio.create_task(self._heartbeat())]
            for v in self.venues:
                if VENUES[v]["markets"]:
                    tasks.append(asyncio.create_task(self._poll_markets(session, v)))
                if VENUES[v]["notices"]:
                    tasks.append(asyncio.create_task(self._poll_notices(session, v)))
            await asyncio.gather(*tasks)


async def load_perps() -> set[str]:
    try:
        async with aiohttp.ClientSession() as s:
            async with s.get("https://fapi.binance.com/fapi/v1/exchangeInfo",
                             timeout=aiohttp.ClientTimeout(total=30)) as r:
                d = await r.json()
        return {x["symbol"] for x in d.get("symbols", [])
                if x.get("status") == "TRADING"}
    except Exception as e:                                      # noqa: BLE001
        log.warning("could not load perp list: %s", e)
        return set()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--venues", default="upbit,bithumb,binance")
    ap.add_argument("--interval", type=float, default=1.5,
                    help="seconds between market-list polls")
    ap.add_argument("--notice-interval", type=float, default=3.0)
    ap.add_argument("--webhook")
    ap.add_argument("--test", action="store_true",
                    help="parse the current feeds once and exit")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)-14s %(message)s",
        datefmt="%H:%M:%S", stream=sys.stdout,
    )
    venues = [v.strip() for v in args.venues.split(",") if v.strip() in VENUES]
    if not venues:
        sys.exit(f"no valid venues; choose from {list(VENUES)}")

    if args.test:
        asyncio.run(_selftest(venues))
        return 0

    tg = TelegramSink()
    sink = Fanout([
        ConsoleSink(quiet=True),
        JsonlSink(OUT_DIR / "listing_alerts.jsonl"),
        WebhookSink(args.webhook) if args.webhook else None,
        tg if tg.enabled else None,
    ])
    perps = asyncio.run(load_perps())
    mon = ListingMonitor(venues, sink, args.interval, args.notice_interval, perps)
    try:
        asyncio.run(mon.run())
    except KeyboardInterrupt:
        mon._save()
        print("\nstopped (state saved)")
    return 0


async def _selftest(venues: list[str]) -> None:
    """Fetch each feed once and show what the parser makes of it."""
    perps = await load_perps()
    async with aiohttp.ClientSession() as s:
        for v in venues:
            for kind in ("markets", "notices"):
                url = VENUES[v][kind]
                if not url:
                    continue
                try:
                    async with s.get(url, headers=UA,
                                     timeout=aiohttp.ClientTimeout(total=15)) as r:
                        data = await r.json(content_type=None)
                except Exception as e:                          # noqa: BLE001
                    print(f"{v:9} {kind:9} FAILED: {e}")
                    continue
                if kind == "markets":
                    print(f"{v:9} {kind:9} OK  {len(data)} markets")
                    continue
                d = data.get("data") or {}
                items = (d.get("notices") or d.get("list")
                         or (d.get("catalogs", [{}])[0].get("articles")
                             if isinstance(d.get("catalogs"), list) else None) or [])
                print(f"{v:9} {kind:9} OK  {len(items)} notices")
                for it in items[:6]:
                    title = str(it.get("title") or "")
                    tk = extract_tickers(title)
                    if is_listing(title) and tk:
                        trad = [f"{t}USDT" for t in tk if f"{t}USDT" in perps]
                        print(f"      LISTING -> {tk}  "
                              f"{'perp: ' + ','.join(trad) if trad else '(no perp)'}")
                        print(f"        {title[:100]}")


if __name__ == "__main__":
    sys.exit(main())
