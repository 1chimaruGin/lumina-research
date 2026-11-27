"""
News and attention signals.

The goal of this package is picking WHICH spiked token runs, and price/volume
alone has now failed that repeatedly. News is a different axis: it is the reason
a token spikes, and unlike the spike itself it is often *leading* — an airdrop,
an exchange listing, a mainnet date or a partnership is announced before the
buying finishes.

Two sources, because they solve different halves of the problem:

  RSS (Cointelegraph, Decrypt, The Block, CryptoSlate, CoinDesk)
      Live, free, no key. Returns only the last ~50 items per feed, so it can
      never be backfilled — it has to be recorded from now on, exactly like
      open interest.

  GDELT 2.0 doc API
      Free, no key, and reaches back years across global news. This is the only
      way to put a news feature into a historical study. Rate limited to about
      one request every 5 seconds, so a backfill is slow but unattended.

Ticker matching is the hard part and is case-sensitive by design — see
`match_tokens`. Matching uppercased text turns "the" into ticker THE and "meme"
into MEME, which made 115 of 124 headlines "match" something.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from xml.etree import ElementTree as ET

import aiohttp

from .config import DATA_DIR

log = logging.getLogger("vss.news")

NEWS_DIR = DATA_DIR / "news"
UA = {"User-Agent": "Mozilla/5.0 (compatible; market-intel/0.1)"}

RSS_FEEDS = {
    "cointelegraph": "https://cointelegraph.com/rss",
    "decrypt": "https://decrypt.co/feed",
    "theblock": "https://www.theblock.co/rss.xml",
    "cryptoslate": "https://cryptoslate.com/feed/",
    "coindesk": "https://www.coindesk.com/arc/outboundfeeds/rss/",
}

GDELT_DOC = "https://api.gdeltproject.org/api/v2/doc/doc"
GDELT_MIN_SPACING = 12.0         # 5s is documented; 8s still throttled hard

# Tickers that are ordinary English words; require the project name instead.
AMBIGUOUS = {
    "PLAY", "HOME", "ALL", "ARIA", "POWER", "STO", "BR", "B", "ACT", "ID",
    "AI", "ME", "NOT", "ONE", "TWO", "USUAL", "MOVE", "SUN", "TIME", "ORDER",
    "FORM", "GO", "TOP", "WIN", "BOND", "GAS", "SAFE", "REZ", "NOM", "DOLO",
}

# Words that mark a crypto context, used to rescue ambiguous tickers.
CRYPTO_CTX = re.compile(
    r"\b(token|coin|crypto|blockchain|airdrop|listing|defi|protocol|"
    r"mainnet|testnet|staking|nft|web3|altcoin|binance|upbit|exchange)\b", re.I)


# ── RSS ─────────────────────────────────────────────────────────────────────

def _text(node, *names) -> str:
    for n in names:
        el = node.find(n)
        if el is not None and el.text:
            return el.text.strip()
    return ""


def parse_rss(xml: str, source: str) -> list[dict]:
    """Parse an RSS/Atom document into a flat list of items."""
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as e:
        log.debug("bad xml from %s: %s", source, e)
        return []

    out = []
    items = root.iter("item")
    for it in items:
        out.append({
            "source": source,
            "title": _text(it, "title"),
            "link": _text(it, "link"),
            "summary": _text(it, "description"),
            "published": _text(it, "pubDate"),
        })
    if not out:                                   # Atom fallback
        ns = "{http://www.w3.org/2005/Atom}"
        for it in root.iter(f"{ns}entry"):
            link = it.find(f"{ns}link")
            out.append({
                "source": source,
                "title": _text(it, f"{ns}title"),
                "link": link.get("href") if link is not None else "",
                "summary": _text(it, f"{ns}summary", f"{ns}content"),
                "published": _text(it, f"{ns}updated", f"{ns}published"),
            })
    return out


async def fetch_rss(session: aiohttp.ClientSession, source: str,
                    url: str) -> list[dict]:
    try:
        async with session.get(url, headers=UA, allow_redirects=True,
                               timeout=aiohttp.ClientTimeout(total=25)) as r:
            r.raise_for_status()
            xml = await r.text()
    except Exception as e:                                      # noqa: BLE001
        log.debug("rss %s failed: %s", source, e)
        return []
    return parse_rss(xml, source)


async def fetch_all_rss(feeds: dict[str, str] | None = None) -> list[dict]:
    feeds = feeds or RSS_FEEDS
    async with aiohttp.ClientSession() as s:
        results = await asyncio.gather(
            *(fetch_rss(s, k, v) for k, v in feeds.items()),
            return_exceptions=True)
    out = []
    for r in results:
        if isinstance(r, list):
            out.extend(r)
    return out


# ── token dictionary ────────────────────────────────────────────────────────

async def coingecko_map(perp_symbols: set[str] | None = None) -> dict[str, dict]:
    """
    {TICKER: {"name": ..., "id": ...}} from CoinGecko's free coin list.

    Needed because matching on the ticker alone is hopeless for names like PLAY
    or HOME; the project name is what actually appears in a headline.
    """
    out: dict[str, dict] = {}
    try:
        async with aiohttp.ClientSession() as sess:
            # /coins/list is NOT ordered by size, so "first entry wins" picks
            # whichever obscure fork sorts first — DOGS became "Doggensnout
            # Skeptic" and returned zero news for a token that is heavily
            # covered. Seed from the market-cap ranking so the dominant token
            # owns its ticker, then fall back to the full list.
            for page in range(1, 5):
                async with sess.get(
                        "https://api.coingecko.com/api/v3/coins/markets",
                        params={"vs_currency": "usd",
                                "order": "market_cap_desc",
                                "per_page": 250, "page": page},
                        headers=UA,
                        timeout=aiohttp.ClientTimeout(total=60)) as r:
                    if r.status != 200:
                        break
                    for c in await r.json():
                        sym = (c.get("symbol") or "").upper()
                        if not sym or len(sym) > 12:
                            continue
                        if perp_symbols is not None and f"{sym}USDT" not in perp_symbols:
                            continue
                        out.setdefault(sym, {"name": c.get("name", ""),
                                             "id": c.get("id", ""),
                                             "rank": c.get("market_cap_rank")})
                await asyncio.sleep(2.5)          # free tier ~30 calls/min

            async with sess.get("https://api.coingecko.com/api/v3/coins/list",
                                headers=UA,
                                timeout=aiohttp.ClientTimeout(total=60)) as r:
                r.raise_for_status()
                for c in await r.json():
                    sym = (c.get("symbol") or "").upper()
                    if not sym or len(sym) > 12 or sym in out:
                        continue
                    if perp_symbols is not None and f"{sym}USDT" not in perp_symbols:
                        continue
                    out[sym] = {"name": c.get("name", ""), "id": c.get("id", ""),
                                "rank": None}
    except Exception as e:                                      # noqa: BLE001
        log.warning("coingecko map failed: %s", e)
    return out


def match_tokens(text: str, token_map: dict[str, dict]) -> list[str]:
    """
    Which tickers does this text plausibly refer to?

    Matching is CASE-SENSITIVE on the original text, which is the whole trick.
    Headlines write tickers in caps ("BTC rises 1.6%") and ordinary English in
    lower case, so uppercasing the text first — as an earlier version did —
    turns the word "the" into ticker THE and "meme" into MEME, and then almost
    every article matches something. Requiring literal caps removes that entire
    class of false positive at a stroke.

    Project names are matched case-sensitively too, and must be distinctive:
    at least 5 characters and not simply a run of common English words, since
    CoinGecko contains entries named things like "the coin" and "1 meme can
    change your life".
    """
    if not text:
        return []
    hits = set()
    has_ctx = bool(CRYPTO_CTX.search(text))

    for sym, meta in token_map.items():
        name = (meta.get("name") or "").strip()
        # case-SENSITIVE: project names are proper nouns and appear capitalised
        # in headlines, so this rejects the ordinary words "based", "cross",
        # "genius" while still catching "Avalanche" or "Bless Network".
        if _name_is_usable(name) and re.search(rf"\b{re.escape(name)}\b", text):
            hits.add(sym)
            continue
        if len(sym) < 3:
            continue                       # 1-2 letter tickers are unusable
        # literal uppercase only — no .upper() on the haystack
        if not re.search(rf"\b{re.escape(sym)}\b", text):
            continue
        if sym in AMBIGUOUS and not has_ctx:
            continue                       # ordinary English word, no context
        hits.add(sym)
    return sorted(hits)


def _name_is_usable(name: str) -> bool:
    """Reject project names too generic to identify anything."""
    if len(name) < 5:
        return False
    words = re.findall(r"[a-z']+", name.lower())
    if words and all(w in COMMON_WORDS for w in words):
        return False
    return True


COMMON_WORDS = {
    "the", "a", "an", "and", "or", "of", "in", "on", "at", "to", "for", "is",
    "it", "as", "by", "be", "can", "your", "life", "one", "two", "coin", "token",
    "my", "we", "you", "this", "that", "all", "new", "up", "down", "meme",
    "change", "with", "from", "have", "has", "not", "no", "yes", "go", "now",
}


# ── GDELT (historical) ──────────────────────────────────────────────────────

class Gdelt:
    """Rate-limited GDELT client. Their limit is ~1 request per 5 seconds."""

    def __init__(self):
        self._last = 0.0

    async def _get(self, session, params: dict, retries: int = 4) -> dict | None:
        """
        One GDELT call, retrying THROUGH throttling.

        An earlier version treated a throttle response as a permanent failure
        and moved on, so 92 of 121 symbols silently returned "no coverage" —
        including ApeCoin, which is obviously covered. A throttle is a
        back-pressure signal, not an answer: back off and ask again.
        """
        for attempt in range(retries):
            gap = time.time() - self._last
            if gap < GDELT_MIN_SPACING:
                await asyncio.sleep(GDELT_MIN_SPACING - gap)
            self._last = time.time()
            try:
                async with session.get(GDELT_DOC, params=params, headers=UA,
                                       timeout=aiohttp.ClientTimeout(total=90)) as r:
                    body = await r.text()
            except Exception as e:                              # noqa: BLE001
                log.debug("gdelt request failed: %s", e)
                await asyncio.sleep(5 * (attempt + 1))
                continue
            if body.lstrip().startswith("{"):
                try:
                    return json.loads(body)
                except json.JSONDecodeError:
                    return None
            # plain-text scolding = throttled; wait longer each time
            wait = 20 * (attempt + 1)
            log.warning("gdelt throttled, retry %d/%d in %ds",
                        attempt + 1, retries, wait)
            await asyncio.sleep(wait)
        log.warning("gdelt gave up after %d throttled attempts", retries)
        return None

    async def article_counts(self, session, query: str, start: datetime,
                             end: datetime) -> list[dict]:
        """
        Daily news-attention series for a query.

        NOTE the units: GDELT `timelinevol` returns each day's matching coverage
        as a PERCENTAGE of all articles it monitored that day, not a count. So
        values are small fractions and summing them is meaningless — compare
        them across symbols and over time instead.
        """
        data = await self._get(session, {
            "query": f'"{query}" sourcelang:english',
            "mode": "timelinevol",
            "format": "json",
            "startdatetime": start.strftime("%Y%m%d%H%M%S"),
            "enddatetime": end.strftime("%Y%m%d%H%M%S"),
        })
        if not data:
            return []
        series = (data.get("timeline") or [{}])[0].get("data", [])
        return [{"date": d.get("date"), "news_share_pct": d.get("value", 0)}
                for d in series]

    async def articles(self, session, query: str, start: datetime,
                       end: datetime, maxrecords: int = 50) -> list[dict]:
        data = await self._get(session, {
            "query": f'"{query}" sourcelang:english',
            "mode": "artlist",
            "format": "json",
            "maxrecords": maxrecords,
            "startdatetime": start.strftime("%Y%m%d%H%M%S"),
            "enddatetime": end.strftime("%Y%m%d%H%M%S"),
        })
        return (data or {}).get("articles", []) or []


# ── storage ─────────────────────────────────────────────────────────────────

def write_jsonl(stream: str, rows: list[dict]) -> Path:
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    path = NEWS_DIR / stream / f"{day}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as fh:
        for r in rows:
            fh.write(json.dumps(r, separators=(",", ":"), default=str) + "\n")
    return path


def seen_path() -> Path:
    return NEWS_DIR / "seen.json"


def load_seen() -> set[str]:
    p = seen_path()
    if p.exists():
        try:
            return set(json.loads(p.read_text()))
        except Exception:                                       # noqa: BLE001
            return set()
    return set()


def save_seen(seen: set[str], keep: int = 5000) -> None:
    p = seen_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(sorted(seen)[-keep:]))
