#!/usr/bin/env python3
"""
enrich_dev_tokens_ath.py — ATH mcap enrichment for dev tokens via GeckoTerminal OHLCV

Pipeline per token:
  1. GeckoTerminal /networks/bsc/tokens/multi/{addrs}  (batch, 30 tokens/call)
       → normalized_total_supply + top_pool_id
  2. GeckoTerminal /networks/bsc/pools/{pool}/ohlcv/day?limit=1000&currency=usd
       → daily candles [ts, open, HIGH, low, close, vol]
       → ath_mcap_usd = max(high) * supply
  3. Fallback — DexScreener /tokens/v1/bsc/{addrs}  (batch)
       → fdv field (current market cap, NOT historical ATH; labelled as "dex_current")

Cache:  one JSON file per token in  --cache-dir  (default: ath_cache/)
        Re-runs skip already-cached tokens. Use  --force  to overwrite.

Output: enriched CSV with columns:
        dev_address, token_name, token_address, graduated,
        ath_mcap_usd, ath_source, current_fdv_usd, supply, num_candles

Usage:
  python3 scripts/enrich_dev_tokens_ath.py
  python3 scripts/enrich_dev_tokens_ath.py --in ../dev_tokens_all.csv --workers 3
  python3 scripts/enrich_dev_tokens_ath.py --max-tokens 100          # quick test
  python3 scripts/enrich_dev_tokens_ath.py --force                   # re-fetch all
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import requests

# ── Paths ─────────────────────────────────────────────────────────────────────
SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT   = SCRIPT_DIR.parent.parent
DATA_ROOT   = SCRIPT_DIR.parent          # dev-dataset/

# ── API constants ─────────────────────────────────────────────────────────────
GECKO_BASE = "https://api.geckoterminal.com/api/v2"
GECKO_HEADERS = {
    "Accept": "application/json;version=20230203",
    "User-Agent": "Mozilla/5.0",
}
# Free tier: 30 req/min. We spread across workers; each worker sleeps GECKO_SLEEP between calls.
# With N workers the effective rate is N / GECKO_SLEEP per second.
# Keep effective rate <= 0.45 req/s (27/min) to stay under 30/min limit.
GECKO_SLEEP   = 3.0  # seconds between requests per worker — 20 req/min, under 30/min free tier
GECKO_RETRIES = 4
GECKO_BATCH   = 30   # max addresses per multi-token call

DEX_BASE     = "https://api.dexscreener.com"
DEX_HEADERS  = {"User-Agent": "Mozilla/5.0"}
DEX_RETRIES  = 3
DEX_BATCH    = 30
DEX_SLEEP    = 0.5  # DexScreener is more generous

HTTP_TIMEOUT = 20   # seconds

OHLCV_DAYS   = 1000  # daily candles (max); covers ~2.7 years


# ── Helpers ───────────────────────────────────────────────────────────────────

def norm_addr(a: str) -> str:
    """Normalise to lowercase 0x-prefixed hex, or '' if invalid."""
    a = (a or "").strip().lower()
    return a if (a.startswith("0x") and len(a) == 42) else ""


def pool_addr_from_gecko_id(pool_id: str) -> str:
    """'bsc_0xABC...' → '0xabc...'"""
    if "_" in pool_id:
        return norm_addr(pool_id.split("_", 1)[1])
    return norm_addr(pool_id)


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ── HTTP helpers ──────────────────────────────────────────────────────────────

def _get_json(
    session: requests.Session,
    url: str,
    headers: dict,
    params: Optional[dict] = None,
    retries: int = 4,
    sleep_s: float = 2.2,
) -> Optional[dict | list]:
    for attempt in range(retries):
        try:
            r = session.get(url, headers=headers, params=params, timeout=HTTP_TIMEOUT)
        except requests.RequestException as e:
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
            return None  # Not found — don't retry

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


def gecko_get(
    session: requests.Session,
    url: str,
    params: Optional[dict] = None,
) -> Optional[dict]:
    time.sleep(GECKO_SLEEP)
    return _get_json(session, url, GECKO_HEADERS, params, GECKO_RETRIES, GECKO_SLEEP)


def dex_get(
    session: requests.Session,
    url: str,
) -> Optional[list | dict]:
    time.sleep(DEX_SLEEP)
    return _get_json(session, url, DEX_HEADERS, None, DEX_RETRIES, DEX_SLEEP)


# ── GeckoTerminal calls ───────────────────────────────────────────────────────

def gecko_multi_token(
    session: requests.Session,
    addrs: list[str],
) -> dict[str, dict]:
    """
    Batch fetch supply + top_pool for up to GECKO_BATCH addresses.
    Returns {token_addr: {"supply": float, "top_pool": str, "fdv_usd": float}}
    """
    joined = ",".join(addrs)
    url = f"{GECKO_BASE}/networks/bsc/tokens/multi/{joined}"
    data = gecko_get(session, url)
    if not data:
        return {}

    out: dict[str, dict] = {}
    for item in data.get("data") or []:
        attr = item.get("attributes") or {}
        addr = norm_addr(attr.get("address") or "")
        if not addr:
            continue

        # Supply — prefer normalized (already divided by 10^decimals)
        supply_raw = attr.get("normalized_total_supply") or attr.get("total_supply")
        try:
            supply = float(supply_raw) if supply_raw else 0.0
        except (ValueError, TypeError):
            supply = 0.0

        # fdv for DexScreener-fallback comparison
        try:
            fdv = float(attr.get("fdv_usd") or 0)
        except (ValueError, TypeError):
            fdv = 0.0

        # Top pool ID from relationships
        top_pools = (
            (item.get("relationships") or {})
            .get("top_pools", {})
            .get("data", [])
        )
        top_pool = ""
        if top_pools:
            top_pool = pool_addr_from_gecko_id(top_pools[0].get("id") or "")

        out[addr] = {"supply": supply, "top_pool": top_pool, "fdv_usd": fdv}

    return out


def gecko_ohlcv_ath(
    session: requests.Session,
    pool_addr: str,
) -> tuple[Optional[float], int]:
    """
    Fetch daily OHLCV for pool_addr.
    Returns (max_high_usd, num_candles). max_high is None if no data.
    Candle format: [timestamp, open, HIGH, low, close, volume]
    """
    url = f"{GECKO_BASE}/networks/bsc/pools/{pool_addr}/ohlcv/day"
    data = gecko_get(session, url, params={"limit": OHLCV_DAYS, "currency": "usd"})
    if not data:
        return None, 0

    candles = (
        (data.get("data") or {})
        .get("attributes", {})
        .get("ohlcv_list") or []
    )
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


# ── DexScreener calls ─────────────────────────────────────────────────────────

def dex_batch_fdv(
    session: requests.Session,
    addrs: list[str],
) -> dict[str, float]:
    """
    Batch fetch current fdv for up to DEX_BATCH addresses.
    Returns {token_addr_lower: fdv_usd}.
    NOTE: fdv is CURRENT market cap, not historical ATH.
    """
    joined = ",".join(addrs)
    url = f"{DEX_BASE}/tokens/v1/bsc/{joined}"
    data = dex_get(session, url)
    if not data:
        return {}

    pairs = data if isinstance(data, list) else data.get("pairs", [])
    out: dict[str, float] = {}
    seen_addrs: set[str] = set()

    for pair in pairs:
        base = pair.get("baseToken") or {}
        addr = norm_addr(base.get("address") or "")
        if not addr or addr in seen_addrs:
            continue
        seen_addrs.add(addr)
        try:
            fdv = float(pair.get("fdv") or 0)
        except (TypeError, ValueError):
            fdv = 0.0
        if fdv > 0:
            out[addr] = fdv

    return out


# ── Cache I/O ─────────────────────────────────────────────────────────────────

def cache_path(cache_dir: Path, token_addr: str) -> Path:
    return cache_dir / f"{token_addr.lower()}.json"


def load_cache(cache_dir: Path, token_addr: str) -> Optional[dict]:
    p = cache_path(cache_dir, token_addr)
    if not p.exists():
        return None
    try:
        with open(p) as f:
            return json.load(f)
    except Exception:
        return None


def save_cache(cache_dir: Path, token_addr: str, entry: dict) -> None:
    p = cache_path(cache_dir, token_addr)
    with open(p, "w") as f:
        json.dump(entry, f)


# ── Per-token result ──────────────────────────────────────────────────────────

def make_result(
    token_addr: str,
    supply: float,
    top_pool: str,
    ath_mcap: Optional[float],
    ath_price: Optional[float],
    num_candles: int,
    current_fdv: float,
    ath_source: str,
) -> dict:
    return {
        "token_address":  token_addr,
        "supply":         supply,
        "top_pool":       top_pool,
        "ath_mcap_usd":   round(ath_mcap, 4) if ath_mcap else None,
        "ath_price_usd":  ath_price,
        "num_candles":    num_candles,
        "current_fdv_usd": round(current_fdv, 4) if current_fdv else None,
        "ath_source":     ath_source,  # "gecko" | "dex_current" | "none"
        "fetched_at":     utc_now(),
    }


# ── Worker: process a batch of tokens ─────────────────────────────────────────

def process_batch(
    tokens: list[str],
    cache_dir: Path,
    force: bool,
    worker_id: int,
    progress_counter: list[int],  # mutable [done, total] shared across workers
) -> dict[str, dict]:
    """
    Process a batch of up to GECKO_BATCH tokens end-to-end.
    Returns {token_addr: result_dict}.
    """
    session = requests.Session()
    results: dict[str, dict] = {}

    # Load already-cached tokens
    to_fetch: list[str] = []
    for addr in tokens:
        if not force:
            cached = load_cache(cache_dir, addr)
            if cached is not None:
                results[addr] = cached
                progress_counter[0] += 1
                continue
        to_fetch.append(addr)

    if not to_fetch:
        return results

    # ── Step 1: GeckoTerminal multi-token (supply + top pool) ──────────────────
    gecko_info = gecko_multi_token(session, to_fetch)

    # Tokens not in gecko info → DexScreener fallback
    no_gecko = [a for a in to_fetch if a not in gecko_info]
    has_gecko = [a for a in to_fetch if a in gecko_info]

    # ── Step 2: OHLCV for tokens with a top pool ──────────────────────────────
    for addr in has_gecko:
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
            # No OHLCV but we have current fdv from gecko token endpoint
            ath_mcap = fdv
            source   = "gecko_fdv_current"

        entry = make_result(addr, supply, pool_to_try, ath_mcap, ath_price, num_candles, fdv, source)
        save_cache(cache_dir, addr, entry)
        results[addr] = entry

        progress_counter[0] += 1
        done, total = progress_counter[0], progress_counter[1]
        ath_str = f"${ath_mcap:,.0f}" if ath_mcap else "—"
        print(
            f"  [{done:>5}/{total}] w{worker_id} {addr[:10]}...  {source:<20} {ath_str}",
            flush=True,
        )

    # ── Step 3: DexScreener fallback for tokens missing from Gecko ────────────
    if no_gecko:
        dex_fdvs = dex_batch_fdv(session, no_gecko)
        for addr in no_gecko:
            fdv = dex_fdvs.get(addr, 0.0)
            if fdv > 0:
                # fdv = current mcap, not ATH; still useful as lower bound
                entry = make_result(addr, 0.0, "", fdv, None, 0, fdv, "dex_current")
            else:
                entry = make_result(addr, 0.0, "", None, None, 0, 0.0, "none")
            save_cache(cache_dir, addr, entry)
            results[addr] = entry

            progress_counter[0] += 1
            done, total = progress_counter[0], progress_counter[1]
            ath_str = f"${fdv:,.0f}" if fdv > 0 else "—"
            print(
                f"  [{done:>5}/{total}] w{worker_id} {addr[:10]}...  {'dex_current':<20} {ath_str}",
                flush=True,
            )

    session.close()
    return results


# ── Main ──────────────────────────────────────────────────────────────────────

def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument(
        "--in", dest="in_path", type=Path,
        default=REPO_ROOT / "dev_tokens_all.csv",
        help="Input CSV with dev_address, token_name, token_address, graduated",
    )
    ap.add_argument(
        "--out", dest="out_path", type=Path,
        default=REPO_ROOT / "dev_tokens_enriched.csv",
        help="Output enriched CSV",
    )
    ap.add_argument(
        "--cache-dir", dest="cache_dir", type=Path,
        default=DATA_ROOT / "ath_cache",
        help="Directory for per-token JSON cache files",
    )
    ap.add_argument(
        "--workers", type=int, default=2,
        help="Parallel worker threads (each throttled to GECKO_SLEEP between calls). "
             "Default 2. Free GeckoTerminal: stay at 1-3.",
    )
    ap.add_argument(
        "--max-tokens", type=int, default=None,
        help="Process only first N unique tokens (useful for testing)",
    )
    ap.add_argument(
        "--force", action="store_true",
        help="Re-fetch even if token is already cached",
    )
    ap.add_argument(
        "--graduated-first", action="store_true",
        help="Process graduated tokens before non-graduated",
    )
    args = ap.parse_args()

    if not args.in_path.is_file():
        print(f"ERROR: input not found: {args.in_path}", file=sys.stderr)
        sys.exit(1)

    args.cache_dir.mkdir(parents=True, exist_ok=True)

    # ── Read input ─────────────────────────────────────────────────────────────
    rows: list[dict] = []
    with open(args.in_path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            rows.append({k: (v or "").strip() for k, v in row.items()})

    # Deduplicate tokens while preserving insertion order
    seen: set[str] = set()
    unique_tokens: list[tuple[str, bool]] = []  # (addr, is_graduated)
    for row in rows:
        addr = norm_addr(row.get("token_address", ""))
        if not addr or addr in seen:
            continue
        seen.add(addr)
        grad = row.get("graduated", "0").strip() == "1"
        unique_tokens.append((addr, grad))

    if args.graduated_first:
        unique_tokens.sort(key=lambda x: (0 if x[1] else 1, unique_tokens.index(x)))

    if args.max_tokens is not None:
        unique_tokens = unique_tokens[: max(0, args.max_tokens)]

    token_addrs = [t[0] for t in unique_tokens]

    # Count already cached
    already_cached = sum(1 for a in token_addrs if not args.force and cache_path(args.cache_dir, a).exists())
    to_fetch_count = len(token_addrs) - already_cached

    print(
        f"Input rows: {len(rows):,}  |  unique tokens: {len(token_addrs):,}  |  "
        f"cached: {already_cached:,}  |  to fetch: {to_fetch_count:,}",
        flush=True,
    )
    print(
        f"Workers: {args.workers}  |  gecko_sleep={GECKO_SLEEP}s  |  "
        f"estimated gecko rate: {args.workers/GECKO_SLEEP*60:.0f} req/min",
        flush=True,
    )

    # ── Split into batches of GECKO_BATCH ─────────────────────────────────────
    batches: list[list[str]] = []
    for i in range(0, len(token_addrs), GECKO_BATCH):
        batches.append(token_addrs[i : i + GECKO_BATCH])

    all_results: dict[str, dict] = {}
    total = len(token_addrs)
    progress_counter = [0, total]  # [done, total] — mutated by workers
    start_time = time.time()

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {
            pool.submit(
                process_batch, batch, args.cache_dir, args.force,
                wi % args.workers, progress_counter,
            ): wi
            for wi, batch in enumerate(batches)
        }
        for fut in as_completed(futures):
            try:
                batch_results = fut.result()
                all_results.update(batch_results)
            except Exception as e:
                print(f"  [batch error] {e}", file=sys.stderr)

    done = progress_counter[0]
    elapsed = time.time() - start_time
    print(f"\nDone: {done:,}/{total:,} tokens in {elapsed/60:.1f}m", flush=True)

    # ── Write output CSV ───────────────────────────────────────────────────────
    out_fields = [
        "dev_address", "token_name", "token_address", "graduated",
        "ath_mcap_usd", "ath_source", "current_fdv_usd",
        "supply", "num_candles",
    ]

    def fmt(v) -> str:
        if v is None:
            return ""
        if isinstance(v, float):
            return f"{v:.4f}" if v < 1 else f"{v:.2f}"
        return str(v)

    with open(args.out_path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=out_fields, extrasaction="ignore")
        w.writeheader()
        for row in rows:
            addr = norm_addr(row.get("token_address", ""))
            res  = all_results.get(addr) or {}
            w.writerow({
                "dev_address":    row.get("dev_address", ""),
                "token_name":     row.get("token_name", ""),
                "token_address":  row.get("token_address", ""),
                "graduated":      row.get("graduated", ""),
                "ath_mcap_usd":   fmt(res.get("ath_mcap_usd")),
                "ath_source":     res.get("ath_source", ""),
                "current_fdv_usd": fmt(res.get("current_fdv_usd")),
                "supply":         fmt(res.get("supply")),
                "num_candles":    res.get("num_candles", ""),
            })

    # ── Summary ────────────────────────────────────────────────────────────────
    with_gecko  = sum(1 for r in all_results.values() if r.get("ath_source") == "gecko")
    with_dex    = sum(1 for r in all_results.values() if r.get("ath_source") == "dex_current")
    with_gcurr  = sum(1 for r in all_results.values() if r.get("ath_source") == "gecko_fdv_current")
    no_data     = sum(1 for r in all_results.values() if r.get("ath_source") == "none")
    with_ath    = sum(1 for r in all_results.values() if r.get("ath_mcap_usd"))

    print(f"\nResults ({len(all_results):,} tokens):")
    print(f"  gecko OHLCV (ATH):    {with_gecko:,}")
    print(f"  gecko fdv (current):  {with_gcurr:,}")
    print(f"  dex fdv (current):    {with_dex:,}")
    print(f"  no data:              {no_data:,}")
    print(f"  with any ath value:   {with_ath:,}")
    print(f"\nWrote: {args.out_path}")


if __name__ == "__main__":
    main()
