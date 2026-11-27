#!/usr/bin/env python3
"""
Step 1: Fetch four.meme token buys (*4444) by KOL wallets on BSC.

Primary data source: BscScan — use your API key from https://bscscan.com/apis
Requests go to the unified Etherscan API v2 endpoint with chainid=56 (BNB Smart Chain).
Legacy api.bscscan.com V1 tokentx is deprecated; v2 + BSCSCAN_API_KEY is the supported path.

Also uses QuickNode (or QUICKNODE_RPC_URL) for a single eth_blockNumber per run.

Output: data/raw/kol_trades_{NAME}.jsonl + kol_trades.jsonl (merged, deduped).
Incremental: without --force, fetches from max(cached block)+1 to head and merges.

Usage (from kol-dataset/):
    python3 scripts/01_fetch_trades.py [--force] [--provider bscscan|moralis] [--sleep 0.22]

    --provider bscscan   (default) BscScan / Etherscan API v2 + BSCSCAN_API_KEY
    --provider moralis    Moralis erc20/transfers if MORALIS_API_KEY is set
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import requests

ROOT = Path(__file__).parent.parent
CONFIG = ROOT / "config"
RAW = ROOT / "data" / "raw"

sys.path.insert(0, str(CONFIG))
import env as _env

_env.load_env()

RPC_URL = (_env.get("QUICK_NODE_BSC_RPC") or _env.get("QUICKNODE_RPC_URL", "")).strip()
BSCSCAN_KEY = _env.get("BSCSCAN_API_KEY", "").strip()
ETHERSCAN_KEY = _env.get("ETHERSCAN_API_KEY", "").strip()
MORALIS_KEY = _env.get("MORALIS_API_KEY", "").strip()

# Unified multichain API (BscScan keys work here with chainid=56)
BSCSCAN_V2_API = "https://api.etherscan.io/v2/api"
MORALIS_BASE = "https://deep-index.moralis.io/api/v2.2"

START_BLOCK = 81_552_547
FOUR_MEME_SUFFIX = "4444"
TOKENTX_OFFSET = 1000
MAX_PAGES = 500
END_BLOCK_FALLBACK = 90_630_000
END_BLOCK = END_BLOCK_FALLBACK


def get_current_block() -> int:
    if not RPC_URL:
        print("WARN: No RPC URL in .env; using fallback end block", file=sys.stderr)
        return END_BLOCK_FALLBACK
    try:
        r = requests.post(
            RPC_URL,
            json={"jsonrpc": "2.0", "id": 1, "method": "eth_blockNumber", "params": []},
            timeout=15,
        )
        return int(r.json()["result"], 16)
    except Exception as e:
        print(f"WARN: eth_blockNumber failed ({e})", file=sys.stderr)
        return END_BLOCK_FALLBACK


def ts_to_iso(ts_str: str) -> str:
    try:
        ts = int(ts_str, 10)
        return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    except (ValueError, OSError):
        return ""


def _bscscan_api_key() -> str:
    k = (BSCSCAN_KEY or ETHERSCAN_KEY).strip()
    if not k:
        print(
            "ERROR: Set BSCSCAN_API_KEY (from https://bscscan.com/apis) or ETHERSCAN_API_KEY in .env",
            file=sys.stderr,
        )
        sys.exit(1)
    return k


def _bscscan_tokentx_page(
    wallet: str,
    start_block: int,
    end_block: int,
    page: int,
    session: requests.Session,
    api_key: str,
    sleep_s: float,
) -> tuple[list[dict], str | None]:
    params = {
        "chainid": "56",
        "module": "account",
        "action": "tokentx",
        "address": wallet.lower(),
        "startblock": str(start_block),
        "endblock": str(end_block),
        "page": str(page),
        "offset": str(TOKENTX_OFFSET),
        "sort": "asc",
        "apikey": api_key,
    }
    backoff = max(sleep_s, 0.05)
    for attempt in range(8):
        time.sleep(sleep_s)
        r = session.get(BSCSCAN_V2_API, params=params, timeout=60)
        if r.status_code == 429:
            time.sleep(backoff)
            backoff = min(backoff * 2, 60.0)
            continue
        r.raise_for_status()
        data = r.json()
        status = str(data.get("status", ""))
        result = data.get("result")
        if status == "0":
            if isinstance(result, str):
                msg = result
                if "rate limit" in msg.lower() or "max rate" in msg.lower():
                    time.sleep(backoff)
                    backoff = min(backoff * 2, 60.0)
                    continue
                return [], msg
            return [], "NOTOK"
        if isinstance(result, str):
            return [], result
        if not isinstance(result, list):
            return [], "unexpected result type"
        return result, None
    return [], "max retries"


def fetch_kol_trades_bscscan(
    kol_name: str,
    kol_address: str,
    start_block: int,
    end_block: int,
    sleep_s: float,
) -> list[dict]:
    api_key = _bscscan_api_key()
    wallet_lower = kol_address.lower()
    trades: list[dict] = []
    session = requests.Session()
    session.headers.update({"Accept": "application/json"})

    for page in range(1, MAX_PAGES + 1):
        results, err = _bscscan_tokentx_page(
            wallet_lower, start_block, end_block, page, session, api_key, sleep_s
        )
        if err and page == 1 and not results:
            raise RuntimeError(err)

        n_raw = len(results)
        added = 0
        for tx in results:
            to_addr = (tx.get("to") or "").lower()
            token_addr = (tx.get("contractAddress") or "").lower()
            if to_addr != wallet_lower:
                continue
            if not token_addr.endswith(FOUR_MEME_SUFFIX):
                continue
            added += 1
            try:
                bn = int(tx.get("blockNumber") or 0)
            except (TypeError, ValueError):
                bn = 0
            trades.append(
                {
                    "kol_name": kol_name,
                    "kol_address": kol_address,
                    "token_address": token_addr,
                    "block_number": bn,
                    "tx_hash": str(tx.get("hash") or "").lower(),
                    "block_timestamp": ts_to_iso(str(tx.get("timeStamp") or "0")),
                    "value_raw": str(tx.get("value") or "0"),
                    "token_name": tx.get("tokenName") or "",
                    "token_symbol": tx.get("tokenSymbol") or "",
                    "from_address": (tx.get("from") or "").lower(),
                }
            )

        print(
            f"    page {page:>3}: raw={n_raw:>4} four.meme_buys+{added:>4} | total={len(trades):>5}"
        )
        if n_raw == 0:
            break
        if n_raw < TOKENTX_OFFSET:
            break

    return trades


def moralis_get(path: str, params: dict) -> dict:
    headers = {"X-API-Key": MORALIS_KEY, "Accept": "application/json"}
    url = MORALIS_BASE + path
    for attempt in range(5):
        try:
            r = requests.get(url, headers=headers, params=params, timeout=30)
            if r.status_code == 429:
                wait = int(r.headers.get("Retry-After", "5"))
                print(f"    [rate-limit] sleeping {wait}s")
                time.sleep(wait)
                continue
            r.raise_for_status()
            return r.json()
        except requests.RequestException:
            if attempt == 4:
                raise
            time.sleep(2**attempt)
    raise RuntimeError("moralis_get failed")


def fetch_kol_trades_moralis(
    kol_name: str, kol_address: str, start_block: int, end_block: int, sleep_s: float
) -> list[dict]:
    del sleep_s  # Moralis uses fixed delay between pages
    if not MORALIS_KEY:
        print("ERROR: MORALIS_API_KEY required for --provider moralis", file=sys.stderr)
        sys.exit(1)
    wallet_lower = kol_address.lower()
    trades: list[dict] = []
    cursor = None
    page = 0
    while page < MAX_PAGES:
        params: dict = {
            "chain": "bsc",
            "from_block": str(start_block),
            "to_block": str(end_block),
            "limit": 100,
            "order": "ASC",
        }
        if cursor:
            params["cursor"] = cursor
        data = moralis_get(f"/{wallet_lower}/erc20/transfers", params)
        results = data.get("result") or []

        for tx in results:
            to_addr = (tx.get("to_address") or "").lower()
            token_addr = (tx.get("address") or "").lower()
            if to_addr != wallet_lower:
                continue
            if not token_addr.endswith(FOUR_MEME_SUFFIX):
                continue
            trades.append(
                {
                    "kol_name": kol_name,
                    "kol_address": kol_address,
                    "token_address": token_addr,
                    "block_number": int(tx.get("block_number") or 0),
                    "tx_hash": (tx.get("transaction_hash") or "").lower(),
                    "block_timestamp": tx.get("block_timestamp") or "",
                    "value_raw": tx.get("value") or "0",
                    "token_name": tx.get("token_name") or "",
                    "token_symbol": tx.get("token_symbol") or "",
                    "from_address": (tx.get("from_address") or "").lower(),
                }
            )

        cursor = data.get("cursor")
        page += 1
        if results:
            print(
                f"    page {page:>3}: +{len(results):>4} | total={len(trades):>5} "
                f"(last block={results[-1].get('block_number')})"
            )
        else:
            print(f"    page {page:>3}: empty")
        if not cursor or not results:
            break
        time.sleep(0.15)

    return trades


def load_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out: list[dict] = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def _default_provider() -> str:
    p = os.environ.get("FETCH_TRADES_PROVIDER", "bscscan").strip().lower()
    if p in ("auto", "etherscan_v2"):
        return "bscscan"
    if p in ("bscscan", "moralis"):
        return p
    return "bscscan"


def main() -> None:
    ap = argparse.ArgumentParser(description="Fetch KOL four.meme buys (BscScan default)")
    ap.add_argument("--force", action="store_true", help="Re-fetch full history from START_BLOCK")
    ap.add_argument(
        "--provider",
        choices=("bscscan", "moralis", "etherscan_v2"),
        default=_default_provider(),
        help="bscscan: Etherscan API v2 + chainid=56 + BSCSCAN_API_KEY (default). "
        "etherscan_v2: same as bscscan. moralis: Moralis API.",
    )
    ap.add_argument(
        "--sleep",
        type=float,
        default=0.22,
        help="Seconds between BscScan paginated requests (rate limits)",
    )
    args = ap.parse_args()

    provider = args.provider
    if provider == "etherscan_v2":
        provider = "bscscan"

    global END_BLOCK
    END_BLOCK = get_current_block()
    print(f"Block range base: {START_BLOCK:,} → {END_BLOCK:,}")
    print(f"Provider: {provider}")

    if provider == "moralis":
        fetch_fn: Callable[..., list[dict]] = fetch_kol_trades_moralis
    else:
        fetch_fn = fetch_kol_trades_bscscan

    with (CONFIG / "kols.json").open(encoding="utf-8") as f:
        kols = json.load(f)

    RAW.mkdir(parents=True, exist_ok=True)
    all_trades: list[dict] = []

    for kol in kols:
        name = kol["name"]
        addr = kol["address"]
        cache_path = RAW / f"kol_trades_{name}.jsonl"

        if args.force:
            start_b = START_BLOCK
            print(f"[{name}] Full fetch from block {start_b:,}")
            wallet_trades = fetch_fn(name, addr, start_b, END_BLOCK, args.sleep)
        else:
            cached = load_jsonl(cache_path)
            if not cached:
                start_b = START_BLOCK
                print(f"[{name}] No cache; full fetch from block {start_b:,}")
                wallet_trades = fetch_fn(name, addr, start_b, END_BLOCK, args.sleep)
            else:
                start_b = max(t["block_number"] for t in cached) + 1
                if start_b > END_BLOCK:
                    print(f"[{name}] Cache up to date (head {END_BLOCK:,}); {len(cached)} rows")
                    wallet_trades = cached
                else:
                    print(
                        f"[{name}] Incremental {start_b:,} → {END_BLOCK:,} ({len(cached)} cached rows)"
                    )
                    new_rows = fetch_fn(name, addr, start_b, END_BLOCK, args.sleep)
                    seen = {t["tx_hash"] for t in cached}
                    merged = list(cached)
                    for t in new_rows:
                        if t["tx_hash"] not in seen:
                            seen.add(t["tx_hash"])
                            merged.append(t)
                    merged.sort(key=lambda x: x["block_number"])
                    wallet_trades = merged

        with cache_path.open("w", encoding="utf-8") as f:
            for t in wallet_trades:
                f.write(json.dumps(t, ensure_ascii=False) + "\n")
        print(f"  → {len(wallet_trades)} trades saved → {cache_path}")
        all_trades.extend(wallet_trades)

    seen: set[tuple[str, str]] = set()
    deduped: list[dict] = []
    for t in all_trades:
        key = (t["kol_address"].lower(), t["tx_hash"].lower())
        if key not in seen:
            seen.add(key)
            deduped.append(t)
    deduped.sort(key=lambda x: x["block_number"])

    merged_path = RAW / "kol_trades.jsonl"
    with merged_path.open("w", encoding="utf-8") as f:
        for t in deduped:
            f.write(json.dumps(t, ensure_ascii=False) + "\n")

    print("\n=== DONE ===")
    print(f"Total trades (deduped): {len(deduped)}")
    print(f"Unique tokens: {len(set(t['token_address'] for t in deduped))}")
    print(f"→ {merged_path}")

    from collections import Counter

    cnt = Counter(t["kol_name"] for t in deduped)
    print("\nPer-KOL:")
    for kol in kols:
        print(f"  {kol['name']}: {cnt.get(kol['name'], 0):>5} buys")


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as e:
        msg = str(e)
        if "not supported for this chain" in msg or "Free API access" in msg:
            print(
                "\nBscScan / Etherscan API: BNB Smart Chain (chainid=56) is not enabled on your "
                "current API plan (common on free tier).\n"
                "Fix: upgrade at https://etherscan.io/apis or https://bscscan.com/apis\n"
                "Or run with --provider moralis and MORALIS_API_KEY in .env\n",
                file=sys.stderr,
            )
            sys.exit(1)
        raise
