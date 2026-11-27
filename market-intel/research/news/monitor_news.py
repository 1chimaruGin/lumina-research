#!/usr/bin/env python3
"""
News monitor + recorder, and a historical news backfill.

    python monitor_news.py --test                 # fetch once, show what matched
    python monitor_news.py                        # run live, record everything
    python monitor_news.py --backfill SKYAIUSDT,BLESSUSDT --days 200

Live mode reads the crypto RSS feeds every minute, maps each headline onto
Binance perp tickers, and appends everything to data/news/. It alerts when a
token that is normally quiet suddenly picks up coverage — attention arriving
*before* the crowd is the part that can still be traded.

RSS cannot be backfilled (each feed serves ~50 recent items), so live recording
is the only way to build that history — same situation as open interest. The
`--backfill` mode uses GDELT instead, which is free and reaches back years, to
produce a daily article-count series per token that can be joined onto past
spikes as a ranking feature.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from pathlib import Path

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from vss import news                                       # noqa: E402
from vss.alerts import ConsoleSink, Fanout, JsonlSink, TelegramSink, WebhookSink  # noqa: E402
from vss.config import OUT_DIR                             # noqa: E402
from monitor_listings import load_perps                    # noqa: E402

log = logging.getLogger("vss.newsmon")


class NewsMonitor:
    def __init__(self, token_map: dict, sink, interval: float = 60.0,
                 window_h: int = 24, surge_min: int = 2):
        self.map = token_map
        self.sink = sink
        self.interval = interval
        self.window = timedelta(hours=window_h)
        self.surge_min = surge_min
        self.seen = news.load_seen()
        self.recent: dict[str, deque] = defaultdict(deque)
        self.stats = {"polls": 0, "items": 0, "matched": 0, "alerts": 0}

    def _prune(self, sym: str, now: datetime) -> None:
        q = self.recent[sym]
        while q and now - q[0][0] > self.window:
            q.popleft()

    async def poll(self) -> None:
        items = await news.fetch_all_rss()
        self.stats["polls"] += 1
        now = datetime.now(timezone.utc)
        fresh, alerts = [], []

        for it in items:
            key = it.get("link") or it.get("title")
            if not key or key in self.seen:
                continue
            self.seen.add(key)
            self.stats["items"] += 1

            text = f"{it.get('title','')} {it.get('summary','')}"
            syms = news.match_tokens(text, self.map)
            it["tickers"] = syms
            it["seen_ts"] = int(now.timestamp() * 1000)
            fresh.append(it)
            if not syms:
                continue
            self.stats["matched"] += 1

            for s in syms:
                self._prune(s, now)
                self.recent[s].append((now, it.get("title", "")))
                n = len(self.recent[s])
                # A token that normally gets no coverage suddenly appearing in
                # several outlets is the signal; steady background noise is not.
                if n == self.surge_min:
                    alerts.append({
                        "symbol": f"{s}USDT", "base": s,
                        "kind": "news_surge", "venue": "rss",
                        "articles_24h": n,
                        "title": it.get("title", ""),
                        "link": it.get("link", ""),
                        "source": it.get("source", ""),
                        "ts": int(now.timestamp() * 1000),
                        "detected_ts": int(now.timestamp() * 1000),
                        "price": 0.0, "ma_ratio": 0.0, "prev_ratio": 0.0,
                        "spike_quote_vol": 0.0, "base_ma": 0.0,
                        "phase": "news", "elapsed_s": 0.0,
                    })

        if fresh:
            news.write_jsonl("rss", fresh)
            news.save_seen(self.seen)
        for a in alerts:
            self.stats["alerts"] += 1
            print(f"\n📰  NEWS SURGE {a['base']}  ({a['articles_24h']} articles/24h)"
                  f"\n    [{a['source']}] {a['title']}\n", flush=True)
            await self.sink.send(a)

    async def run(self) -> None:
        log.info("news monitor: %d feeds, %d tickers mapped, every %.0fs",
                 len(news.RSS_FEEDS), len(self.map), self.interval)
        while True:
            t0 = time.time()
            try:
                await self.poll()
            except Exception as e:                              # noqa: BLE001
                log.warning("poll error: %s", e)
            if self.stats["polls"] % 10 == 1:
                log.info("polls=%d items=%d matched=%d alerts=%d",
                         self.stats["polls"], self.stats["items"],
                         self.stats["matched"], self.stats["alerts"])
            await asyncio.sleep(max(self.interval - (time.time() - t0), 5.0))


async def backfill(symbols: list[str], days: int, token_map: dict) -> None:
    """
    Daily GDELT news-attention series per token, written INCREMENTALLY.

    A GDELT backfill takes ~25 minutes at the spacing their throttle demands.
    An earlier version accumulated everything in memory and wrote once at the
    end, so when the run was killed 20 minutes in, every row was lost. Each
    symbol is now appended as soon as it returns, and already-fetched symbols
    are skipped, so an interrupted run resumes instead of restarting.
    """
    import pandas as pd

    out = OUT_DIR / "news_history.csv"
    done: set[str] = set()
    if out.exists():
        try:
            prev = pd.read_csv(out)
            if "news_share_pct" in prev.columns:      # ignore the old schema
                done = set(prev["symbol"].unique())
                log.info("resuming: %d symbols already fetched", len(done))
            else:
                out.unlink()
        except Exception:                                       # noqa: BLE001
            pass

    g = news.Gdelt()
    end = datetime.now(timezone.utc)
    start = end - timedelta(days=days)
    total = 0
    async with aiohttp.ClientSession() as s:
        for i, sym in enumerate(symbols, 1):
            if sym in done:
                continue
            base = sym.replace("USDT", "")
            query = token_map.get(base, {}).get("name") or base
            counts = await g.article_counts(s, query, start, end)
            rows = [{"symbol": sym, "base": base, "query": query,
                     "date": c["date"], "news_share_pct": c["news_share_pct"]}
                    for c in counts]
            if rows:
                df = pd.DataFrame(rows)
                df.to_csv(out, mode="a", header=not out.exists(), index=False)
                total += len(df)
            log.info("[%d/%d] %-14s query=%-24s %d points (total %d)",
                     i, len(symbols), sym, query, len(counts), total)

    if out.exists():
        df = pd.read_csv(out)
        agg = df.groupby("symbol")["news_share_pct"].agg(["count", "mean", "max"])
        print(f"\n{len(df):,} rows, {len(agg)} symbols -> {out}")
        print(f"{(agg['max'] > 0).sum()}/{len(agg)} symbols have any coverage")
        print(agg.sort_values("max", ascending=False).head(12).to_string())
    else:
        print("no GDELT data returned")


async def run_test(token_map: dict) -> None:
    items = await news.fetch_all_rss()
    print(f"{len(items)} items from {len(news.RSS_FEEDS)} feeds\n")
    by_src: dict[str, int] = {}
    matched = 0
    for it in items:
        by_src[it["source"]] = by_src.get(it["source"], 0) + 1
    for src, n in sorted(by_src.items()):
        print(f"  {src:<16} {n:>3} items")
    print()
    for it in items:
        syms = news.match_tokens(f"{it.get('title','')} {it.get('summary','')}",
                                 token_map)
        if syms:
            matched += 1
            if matched <= 15:
                print(f"  {','.join(syms):<22} [{it['source']}] "
                      f"{it['title'][:78]}")
    print(f"\n{matched}/{len(items)} items matched a tradable perp ticker")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--test", action="store_true", help="one fetch, then exit")
    ap.add_argument("--backfill", help="comma-separated symbols for GDELT history")
    ap.add_argument("--days", type=int, default=180)
    ap.add_argument("--interval", type=float, default=60.0)
    ap.add_argument("--surge-min", type=int, default=2,
                    help="articles within the window that trigger an alert")
    ap.add_argument("--webhook")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)-14s %(message)s",
        datefmt="%H:%M:%S", stream=sys.stdout)

    perps = asyncio.run(load_perps())
    tmap = asyncio.run(news.coingecko_map(perps))
    if not tmap:
        sys.exit("could not build the ticker map from CoinGecko")
    log.info("%d perp tickers mapped to project names", len(tmap))

    if args.test:
        asyncio.run(run_test(tmap))
        return 0
    if args.backfill:
        syms = [s.strip().upper() for s in args.backfill.split(",")]
        asyncio.run(backfill(syms, args.days, tmap))
        return 0

    tg = TelegramSink()
    sink = Fanout([
        ConsoleSink(quiet=True),
        JsonlSink(OUT_DIR / "news_alerts.jsonl"),
        WebhookSink(args.webhook) if args.webhook else None,
        tg if tg.enabled else None,
    ])
    mon = NewsMonitor(tmap, sink, args.interval, surge_min=args.surge_min)
    try:
        asyncio.run(mon.run())
    except KeyboardInterrupt:
        news.save_seen(mon.seen)
        print("\nstopped (state saved)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
