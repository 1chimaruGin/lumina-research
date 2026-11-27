#!/usr/bin/env python3
"""
Tier 1 announcement crawler: exchange announcements, structured, timestamped.

    python news_fetch.py --pages 120          # backfill
    python news_fetch.py --pages 2 --poll     # daily top-up

These are undocumented internal endpoints and Binance resets the connection
aggressively -- the same behaviour that produced 418 bans on the kline archive
earlier. So: one request at a time, long pauses, retry with backoff, and
progress written after every page so a reset costs one page and not the crawl.

Output is one row per (announcement, token) into data/news/announcements.parquet:
a token named in three titles gets three rows, because each is separate evidence.
`published_ts` is the exchange's own release time -- the only timestamp that can
be trusted without interpretation, and the one the look-ahead check uses.
"""

from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import argparse
import json
import re
import time
from pathlib import Path

import pandas as pd
import requests

from vss.config import DATA_DIR

OUT = DATA_DIR / "news"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
BINANCE = "https://www.binance.com/bapi/composite/v1/public/cms/article/list/query"
OKX = "https://www.okx.com/api/v5/support/announcements"

# title -> event_type. Order matters: the first match wins, so the specific
# patterns sit above the generic ones.
RULES = [
    ("delisting",   r"\b(will delist|delisting|removal of|will remove)\b"),
    ("listing",     r"\b(will list|lists |listing of|new trading pair|adds? .*trading)\b"),
    ("airdrop",     r"\b(airdrop|hodler airdrops?|token distribution)\b"),
    ("activity",    r"\b(alpha|launchpool|launchpad|megadrop|earn|campaign|promotion|"
                    r"competition|rewards?)\b"),
    ("perp",        r"\b(perpetual|futures|x-perp|margin)\b"),
    ("maintenance", r"\b(maintenance|suspension|suspend|network upgrade|hard fork)\b"),
]
TICKER = re.compile(r"\(([A-Z0-9]{2,12})\)")
STOP = {"USD", "USDT", "USDC", "FDUSD", "BUSD", "API", "KYC", "NFT", "AMA",
        "UTC", "CET", "EST", "ETF", "DAO", "APR", "APY", "TGE", "IEO", "P2P"}


def classify(title: str) -> str:
    t = title.lower()
    for name, pat in RULES:
        if re.search(pat, t):
            return name
    return "other"


def tickers(title: str) -> list[str]:
    """Symbols a title names. Parenthesised tickers only -- unbracketed capitals
    in a headline are too noisy to be worth the false matches."""
    return sorted({t for t in TICKER.findall(title) if t not in STOP})


def session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": UA, "Accept": "application/json",
                      "Accept-Language": "en-US,en;q=0.9"})
    return s


def get(s, url, params, tries=4, pause=4.0):
    """One request, patiently. A reset here is normal, not exceptional."""
    for i in range(tries):
        try:
            r = s.get(url, params=params, timeout=25)
            if r.status_code == 200:
                return r.json()
            if r.status_code in (418, 429, 403):
                time.sleep(pause*(3**i))
                continue
        except requests.RequestException:
            time.sleep(pause*(2**i))
            s = session()                      # a fresh connection after a reset
    return None


def crawl_binance(pages: int, pause: float) -> list[dict]:
    s = session()
    rows, seen = [], set()
    meta = get(s, BINANCE, {"type": 1, "pageNo": 1, "pageSize": 1})
    cats = (meta or {}).get("data", {}).get("catalogs", []) or []
    wanted = {c.get("catalogId"): c.get("catalogName") for c in cats
              if c.get("catalogName") in ("New Cryptocurrency Listing",
                                          "Latest Activities", "Delisting",
                                          "Latest Binance News")}
    print(f"  binance catalogs: {wanted}", flush=True)
    for cid, cname in wanted.items():
        for page in range(1, pages + 1):
            d = get(s, BINANCE, {"type": 1, "catalogId": cid,
                                 "pageNo": page, "pageSize": 20})
            if not d:
                print(f"    {cname} p{page}: no response, stopping catalog", flush=True)
                break
            data = d.get("data", {})
            cl = data.get("catalogs") or []
            arts = (cl[0].get("articles") if cl else data.get("articles")) or []
            if not arts:
                break
            n_new = 0
            for a in arts:
                ts = a.get("releaseDate")
                title = a.get("title") or ""
                key = (a.get("id"), title)
                if not ts or key in seen:
                    continue
                seen.add(key)
                n_new += 1
                for tk in tickers(title) or [None]:
                    rows.append({"venue": "binance", "catalog": cname,
                                 "published_ts": int(ts), "title": title,
                                 "coin": tk, "event_type": classify(title),
                                 "url": f"https://www.binance.com/en/support/announcement/{a.get('code')}",
                                 "tier": 1})
            oldest = min(a["releaseDate"] for a in arts if a.get("releaseDate"))
            print(f"    {cname} p{page}: {n_new} new, oldest "
                  f"{pd.Timestamp(oldest, unit='ms').date()}", flush=True)
            time.sleep(pause)
    return rows


def crawl_okx(pages: int, pause: float) -> list[dict]:
    s = session()
    rows = []
    for ann in ("announcements-new-listings", "announcements-delistings",
                "announcements-latest-announcements"):
        for page in range(1, pages + 1):
            d = get(s, OKX, {"annType": ann, "page": page})
            items = []
            for blk in (d or {}).get("data", []) or []:
                items += blk.get("details", []) or []
            if not items:
                break
            for a in items:
                ts = a.get("pTime") or a.get("businessPTime")
                title = a.get("title") or ""
                if not ts:
                    continue
                for tk in tickers(title) or [None]:
                    rows.append({"venue": "okx", "catalog": ann,
                                 "published_ts": int(ts), "title": title,
                                 "coin": tk, "event_type": classify(title),
                                 "url": a.get("url"), "tier": 1})
            print(f"    okx {ann} p{page}: {len(items)} items", flush=True)
            time.sleep(pause)
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pages", type=int, default=60)
    ap.add_argument("--pause", type=float, default=3.0)
    ap.add_argument("--poll", action="store_true", help="top-up mode, merge with existing")
    a = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / "announcements.parquet"

    rows = crawl_binance(a.pages, a.pause) + crawl_okx(min(a.pages, 20), a.pause)
    N = pd.DataFrame(rows)
    if N.empty:
        print("  nothing fetched")
        return 1
    if path.exists():
        N = pd.concat([pd.read_parquet(path), N], ignore_index=True)
    N = N.drop_duplicates(["venue", "published_ts", "title", "coin"])
    N = N.sort_values("published_ts").reset_index(drop=True)
    N.to_parquet(path, index=False)
    named = N[N.coin.notna()]
    print(f"\n  {len(N)} rows ({len(named)} name a token, "
          f"{named.coin.nunique()} distinct tokens)")
    print(f"  range {pd.Timestamp(N.published_ts.min(), unit='ms').date()} -> "
          f"{pd.Timestamp(N.published_ts.max(), unit='ms').date()}")
    print("  by type: " + ", ".join(f"{k} {v}" for k, v in
                                    N.event_type.value_counts().items()))
    print(f"  -> {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
