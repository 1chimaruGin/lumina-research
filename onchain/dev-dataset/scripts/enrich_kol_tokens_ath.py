#!/usr/bin/env python3
"""
enrich_kol_tokens_ath.py — ATH enrichment for tokens that at least one KOL bought.

Reads dev_tokens_kol_map.csv (rows where first_kol_name != <nil>), pulls ATH
data from the existing ath_cache/ (shared with enrich_dev_tokens_ath.py), fetches
any missing tokens, and writes an enriched CSV.

Output columns:
  dev_address, token_name, token_address, graduated,
  first_kol_name, first_kol_buy_time,
  ath_mcap_usd, ath_source, current_fdv_usd, supply, num_candles

Usage:
  python3 scripts/enrich_kol_tokens_ath.py
  python3 scripts/enrich_kol_tokens_ath.py --in ../dev_tokens_kol_map.csv
  python3 scripts/enrich_kol_tokens_ath.py --force    # re-fetch all
"""
from __future__ import annotations

import csv
import json
import sys
import time
import argparse
from pathlib import Path
from datetime import datetime, timezone
from typing import Optional

import requests

SCRIPT_DIR = Path(__file__).resolve().parent
DATA_ROOT  = SCRIPT_DIR.parent   # dev-dataset/
REPO_ROOT  = DATA_ROOT.parent

# Reuse same cache directory as enrich_dev_tokens_ath.py
DEFAULT_CACHE_DIR = DATA_ROOT / "ath_cache"
DEFAULT_IN        = REPO_ROOT / "dev_tokens_kol_map.csv"
DEFAULT_OUT       = REPO_ROOT / "kol_tokens_enriched.csv"

GECKO_BASE    = "https://api.geckoterminal.com/api/v2"
GECKO_HEADERS = {"Accept": "application/json;version=20230203", "User-Agent": "Mozilla/5.0"}
GECKO_SLEEP   = 3.0   # 20 req/min safely under 30/min free tier limit
GECKO_RETRIES = 4
GECKO_BATCH   = 30

DEX_BASE    = "https://api.dexscreener.com"
DEX_HEADERS = {"User-Agent": "Mozilla/5.0"}
DEX_SLEEP   = 0.5
DEX_RETRIES = 3
DEX_BATCH   = 30

HTTP_TIMEOUT = 20
OHLCV_DAYS   = 1000


def norm_addr(a: str) -> str:
    a = (a or "").strip().lower()
    return a if (a.startswith("0x") and len(a) == 42) else ""


def pool_addr_from_gecko_id(gid: str) -> str:
    if "_" in gid:
        return norm_addr(gid.split("_", 1)[1])
    return norm_addr(gid)


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _get_json(session, url, headers, params=None, retries=4, sleep_s=2.2):
    for attempt in range(retries):
        try:
            r = session.get(url, headers=headers, params=params, timeout=HTTP_TIMEOUT)
        except requests.RequestException:
            if attempt < retries - 1:
                time.sleep(sleep_s * (attempt + 1))
                continue
            return None
        if r.status_code == 429:
            header_val = float(r.headers.get("Retry-After") or 0)
            wait = max(header_val, 60.0)  # always wait at least 60s on 429
            print(f"  [429] rate limited — waiting {wait:.0f}s ...", flush=True)
            time.sleep(wait)
            continue  # always retry, don't count against retries
        if r.status_code == 404:
            return None
        if r.status_code != 200:
            if attempt < retries - 1:
                time.sleep(sleep_s * (attempt + 1))
                continue
            return None
        try:
            return r.json()
        except Exception:
            return None
    return None


def gecko_get(session, url, params=None):
    time.sleep(GECKO_SLEEP)
    return _get_json(session, url, GECKO_HEADERS, params, GECKO_RETRIES, GECKO_SLEEP)


def dex_get(session, url):
    time.sleep(DEX_SLEEP)
    return _get_json(session, url, DEX_HEADERS, None, DEX_RETRIES, DEX_SLEEP)


def gecko_multi_token(session, addrs: list[str]) -> dict[str, dict]:
    url  = f"{GECKO_BASE}/networks/bsc/tokens/multi/{','.join(addrs)}"
    data = gecko_get(session, url)
    if not data:
        return {}
    out: dict[str, dict] = {}
    for item in data.get("data") or []:
        attr = item.get("attributes") or {}
        addr = norm_addr(attr.get("address") or "")
        if not addr:
            continue
        try:
            supply = float(attr.get("normalized_total_supply") or attr.get("total_supply") or 0)
        except (ValueError, TypeError):
            supply = 0.0
        try:
            fdv = float(attr.get("fdv_usd") or 0)
        except (ValueError, TypeError):
            fdv = 0.0
        top_pools = ((item.get("relationships") or {}).get("top_pools", {}).get("data", []))
        top_pool = pool_addr_from_gecko_id(top_pools[0].get("id") or "") if top_pools else ""
        out[addr] = {"supply": supply, "top_pool": top_pool, "fdv_usd": fdv}
    return out


def gecko_ohlcv_ath(session, pool_addr: str) -> tuple[Optional[float], int]:
    url  = f"{GECKO_BASE}/networks/bsc/pools/{pool_addr}/ohlcv/day"
    data = gecko_get(session, url, params={"limit": OHLCV_DAYS, "currency": "usd"})
    if not data:
        return None, 0
    candles = ((data.get("data") or {}).get("attributes", {}).get("ohlcv_list") or [])
    if not candles:
        return None, 0
    max_high = 0.0
    for c in candles:
        if len(c) >= 3:
            try:
                h = float(c[2])
                if h > max_high:
                    max_high = h
            except (TypeError, ValueError):
                pass
    return (max_high if max_high > 0 else None), len(candles)


def dex_batch_fdv(session, addrs: list[str]) -> dict[str, float]:
    url  = f"{DEX_BASE}/tokens/v1/bsc/{','.join(addrs)}"
    data = dex_get(session, url)
    if not data:
        return {}
    pairs = data if isinstance(data, list) else data.get("pairs", [])
    out: dict[str, float] = {}
    seen: set[str] = set()
    for pair in pairs:
        base = pair.get("baseToken") or {}
        addr = norm_addr(base.get("address") or "")
        if not addr or addr in seen:
            continue
        seen.add(addr)
        try:
            fdv = float(pair.get("fdv") or 0)
        except (TypeError, ValueError):
            fdv = 0.0
        if fdv > 0:
            out[addr] = fdv
    return out


def load_cache(cache_dir: Path, addr: str) -> Optional[dict]:
    p = cache_dir / f"{addr.lower()}.json"
    if not p.exists():
        return None
    try:
        with open(p) as f:
            return json.load(f)
    except Exception:
        return None


def save_cache(cache_dir: Path, addr: str, entry: dict) -> None:
    p = cache_dir / f"{addr.lower()}.json"
    with open(p, "w") as f:
        json.dump(entry, f)


def make_result(addr, supply, top_pool, ath_mcap, ath_price, num_candles, current_fdv, source):
    return {
        "token_address":   addr,
        "supply":          supply,
        "top_pool":        top_pool,
        "ath_mcap_usd":    round(ath_mcap, 4) if ath_mcap else None,
        "ath_price_usd":   ath_price,
        "num_candles":     num_candles,
        "current_fdv_usd": round(current_fdv, 4) if current_fdv else None,
        "ath_source":      source,
        "fetched_at":      utc_now(),
    }


def fetch_missing(addrs: list[str], cache_dir: Path) -> dict[str, dict]:
    """Fetch ATH data for uncached tokens. Returns {addr: result}."""
    session  = requests.Session()
    results: dict[str, dict] = {}
    total    = len(addrs)

    # Process in GECKO_BATCH-sized chunks
    for chunk_start in range(0, total, GECKO_BATCH):
        chunk = addrs[chunk_start: chunk_start + GECKO_BATCH]

        # Step 1: Gecko multi-token
        gecko_info = gecko_multi_token(session, chunk)
        has_gecko  = [a for a in chunk if a in gecko_info]
        no_gecko   = [a for a in chunk if a not in gecko_info]

        # Step 2: OHLCV for gecko tokens
        for i, addr in enumerate(has_gecko):
            info   = gecko_info[addr]
            supply = info["supply"]
            pool   = info["top_pool"]
            fdv    = info["fdv_usd"]

            ath_mcap = ath_price = None
            num_candles = 0
            source = "none"

            # For bonding curve (pre-graduation) tokens, top_pool is empty
            # but GeckoTerminal exposes OHLCV using the token address as pool address
            pool_to_try = pool if pool else addr
            if supply > 0:
                max_high, num_candles = gecko_ohlcv_ath(session, pool_to_try)
                if max_high is not None:
                    ath_mcap  = max_high * supply
                    ath_price = max_high
                    source    = "gecko"

            if ath_mcap is None and fdv > 0:
                ath_mcap = fdv
                source   = "gecko_fdv_current"

            entry = make_result(addr, supply, pool_to_try, ath_mcap, ath_price, num_candles, fdv, source)
            save_cache(cache_dir, addr, entry)
            results[addr] = entry

            done = chunk_start + i + 1
            ath_str = f"${ath_mcap:,.0f}" if ath_mcap else "—"
            print(f"  [{done:>3}/{total}] {addr[:12]}...  {source:<22} {ath_str}", flush=True)

        # Step 3: DexScreener fallback
        if no_gecko:
            dex_fdvs = dex_batch_fdv(session, no_gecko)
            for i, addr in enumerate(no_gecko):
                fdv = dex_fdvs.get(addr, 0.0)
                source = "dex_current" if fdv > 0 else "none"
                entry = make_result(addr, 0.0, "", fdv if fdv > 0 else None, None, 0, fdv, source)
                save_cache(cache_dir, addr, entry)
                results[addr] = entry

                done = chunk_start + len(has_gecko) + i + 1
                ath_str = f"${fdv:,.0f}" if fdv > 0 else "—"
                print(f"  [{done:>3}/{total}] {addr[:12]}...  {source:<22} {ath_str}", flush=True)

    session.close()
    return results


def fmt(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float):
        return f"{v:.4f}" if v < 1 else f"{v:.2f}"
    return str(v)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--in",        dest="in_path",   type=Path, default=DEFAULT_IN)
    ap.add_argument("--out",       dest="out_path",  type=Path, default=DEFAULT_OUT)
    ap.add_argument("--cache-dir", dest="cache_dir", type=Path, default=DEFAULT_CACHE_DIR)
    ap.add_argument("--force", action="store_true", help="Re-fetch even if cached")
    ap.add_argument("--retry-none", action="store_true",
                    help="Re-fetch tokens whose cached result is ath_source=none")
    args = ap.parse_args()

    if not args.in_path.exists():
        sys.exit(f"Input not found: {args.in_path}")
    args.cache_dir.mkdir(parents=True, exist_ok=True)

    # ── Read kol_map, keep only rows with actual KOL buys ─────────────────────
    rows: list[dict] = []
    with open(args.in_path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            kol = (row.get("first_kol_name") or "").strip()
            if not kol or kol == "<nil>":
                continue
            addr = norm_addr(row.get("token_address") or "")
            if not addr:
                continue
            rows.append({k: (v or "").strip() for k, v in row.items()})

    # Unique token addrs (preserve first occurrence order)
    seen: set[str] = set()
    unique_addrs: list[str] = []
    for row in rows:
        addr = norm_addr(row.get("token_address") or "")
        if addr and addr not in seen:
            seen.add(addr)
            unique_addrs.append(addr)

    # ── Split cached vs missing ────────────────────────────────────────────────
    cached_results: dict[str, dict] = {}
    missing: list[str] = []
    for addr in unique_addrs:
        if not args.force:
            c = load_cache(args.cache_dir, addr)
            if c is not None:
                # --retry-none: treat cached "none" as missing so we try again
                if args.retry_none and c.get("ath_source") == "none":
                    missing.append(addr)
                else:
                    cached_results[addr] = c
                continue
        missing.append(addr)

    retrying = sum(1 for a in missing if load_cache(args.cache_dir, a) is not None) if args.retry_none else 0
    print(
        f"KOL-bought tokens: {len(unique_addrs):,}  |  cached: {len(cached_results):,}  |  "
        f"to fetch: {len(missing):,}" + (f"  (retrying {retrying} 'none')" if retrying else ""),
        flush=True,
    )

    # ── Fetch missing ──────────────────────────────────────────────────────────
    fetched: dict[str, dict] = {}
    if missing:
        print(f"Fetching {len(missing)} tokens (~{len(missing)*GECKO_SLEEP*2/60:.0f} min)...", flush=True)
        fetched = fetch_missing(missing, args.cache_dir)

    all_results = {**cached_results, **fetched}

    # ── Write output CSV ───────────────────────────────────────────────────────
    out_fields = [
        "dev_address", "token_name", "token_address", "graduated",
        "first_kol_name", "first_kol_buy_time",
        "ath_mcap_usd", "ath_source", "current_fdv_usd", "supply", "num_candles",
    ]

    with open(args.out_path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=out_fields, extrasaction="ignore")
        w.writeheader()
        for row in rows:
            addr = norm_addr(row.get("token_address") or "")
            res  = all_results.get(addr) or {}
            w.writerow({
                "dev_address":      row.get("dev_address", ""),
                "token_name":       row.get("token_name", ""),
                "token_address":    row.get("token_address", ""),
                "graduated":        row.get("graduated", ""),
                "first_kol_name":   row.get("first_kol_name", ""),
                "first_kol_buy_time": row.get("first_kol_buy_time", ""),
                "ath_mcap_usd":     fmt(res.get("ath_mcap_usd")),
                "ath_source":       res.get("ath_source", ""),
                "current_fdv_usd":  fmt(res.get("current_fdv_usd")),
                "supply":           fmt(res.get("supply")),
                "num_candles":      res.get("num_candles", ""),
            })

    # ── Summary ────────────────────────────────────────────────────────────────
    with_gecko  = sum(1 for r in all_results.values() if r.get("ath_source") == "gecko")
    with_gcurr  = sum(1 for r in all_results.values() if r.get("ath_source") == "gecko_fdv_current")
    with_dex    = sum(1 for r in all_results.values() if r.get("ath_source") == "dex_current")
    no_data     = sum(1 for r in all_results.values() if r.get("ath_source") == "none")
    with_ath    = sum(1 for r in all_results.values() if r.get("ath_mcap_usd"))

    print(f"\nResults ({len(all_results):,} unique tokens, {len(rows):,} KOL-buy rows):")
    print(f"  gecko OHLCV (ATH):    {with_gecko:,}")
    print(f"  gecko fdv (current):  {with_gcurr:,}")
    print(f"  dex fdv (current):    {with_dex:,}")
    print(f"  no data:              {no_data:,}")
    print(f"  with any ATH value:   {with_ath:,}")
    print(f"\nWrote: {args.out_path}")


if __name__ == "__main__":
    main()
