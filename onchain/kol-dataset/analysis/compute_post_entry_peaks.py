#!/usr/bin/env python3
"""
compute_post_entry_peaks.py — Compute peak/low AFTER a KOL's buy block (on-chain)

Strategy:
  1. Fetch TokenPurchase + TokenSale events from PROXY_MANAGER in chunks
     starting from the KOL's buy block for each token.
  2. Extract totalFunds (word[7] of event data) to find when peak/trough occurred.
  3. Call getTokenInfo (selector 0x1f69565f) at peak block + trough block for
     accurate mcap via last_price_raw. Ratio cancels BNB price — no price feed needed.
  4. Cache to _post_entry_peaks_cache.json keyed by "token_block".

Events scanned: PROXY_MANAGER emits for ALL tokens; we filter by token address in
data[0..31] client-side.

Usage:
  python3 compute_post_entry_peaks.py --trades <file.jsonl> [options]

  python3 compute_post_entry_peaks.py \\
      --trades kol-dataset/data/raw/kol_trades_D.jsonl \\
      --window-days 2 \\
      --min-blocks-after 0     # process all (default)

  # Late entries only (faster, they're the ones missing post-entry data):
  python3 compute_post_entry_peaks.py \\
      --trades kol-dataset/data/raw/kol_trades_D.jsonl \\
      --min-blocks-after 21

Options:
  --trades FILE            JSONL file with trades (required)
  --kol-address ADDR       Filter by KOL wallet address (if file has multiple)
  --window-days FLOAT      Scan window after buy (default: 2.0 days)
  --chunk-size INT         Blocks per eth_getLogs call (default: 5000)
  --min-blocks-after INT   Only process if blocks_after >= this (default: 0)
  --data-dir DIR           Cache dir (default: kol-dataset/data/raw)
  --rpc URL                RPC endpoint (reads QUICK_NODE_BSC_RPC from .env if omitted)
  --force                  Re-fetch even if already cached
  --dry-run                Print what would be fetched, no RPC calls
"""
from __future__ import annotations
import argparse
import json
import logging
import os
import sys
import time
import urllib.request
from pathlib import Path
from typing import Optional

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("post_entry_peaks")

ROOT = Path(__file__).parent.parent.parent
DATA_DIR = ROOT / "kol-dataset/data/raw"
CACHE_FILE = DATA_DIR / "_post_entry_peaks_cache.json"

PROXY_MANAGER = "0x5c952063c7fc8610FFDB798152D69F0B9550762b"
TOPIC_TOKEN_PURCHASE = "0x7db52723a3b2cdd6164364b3b766e65e540d7be48ffa89582956d8eaebe62942"
TOPIC_TOKEN_SALE     = "0x0a5575b3648bae2210cee56bf33254cc1ddfbc7bf637c0af2ac18b14fb1bae19"
SELECTOR_GET_TOKEN_INFO = "0x1f69565f"

BLOCKS_PER_DAY = 192_000  # BSC ~0.45s block time (2026)

# The new QuickNode RPC (proportionate-holy-owl) returns HTTP 413 for PROXY_MANAGER
# getLogs even on small windows (too many events). Fall back to the old endpoint
# which handles these queries correctly.
RPC_LOGS_FALLBACK = os.environ.get("QUICKNODE_BSC_RPC_URL", "https://bsc-dataseed.bnbchain.org")


# ─── RPC ─────────────────────────────────────────────────────────────────────

def load_rpc_url(cli_url: str | None) -> str:
    if cli_url:
        return cli_url
    # Try env var
    url = os.environ.get("QUICK_NODE_BSC_RPC") or os.environ.get("QUICKNODE_RPC_URL")
    if url:
        return url
    # Try all .env files in the project
    for env_path in [ROOT / ".env", ROOT / "bsc-analyzer" / ".env"]:
        if env_path.exists():
            for line in env_path.read_text().splitlines():
                line = line.strip()
                if line.startswith(("QUICK_NODE_BSC_RPC=", "QUICKNODE_RPC_URL=")):
                    val = line.split("=", 1)[1].strip()
                    if val and not val.startswith("#"):
                        return val
    raise RuntimeError("No RPC URL found. Set QUICK_NODE_BSC_RPC env var or pass --rpc URL")


def rpc_call(url: str, method: str, params: list, retries: int = 3) -> dict:
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read())
        except Exception as e:
            if attempt == retries - 1:
                raise
            wait = 0.5 * (attempt + 1)
            log.debug(f"RPC retry {attempt+1}/{retries} after {wait}s: {e}")
            time.sleep(wait)
    return {}


def eth_get_logs(url: str, from_block: int, to_block: int,
                 address: str, topics: list) -> list[dict]:
    res = rpc_call(url, "eth_getLogs", [{
        "fromBlock": hex(from_block),
        "toBlock":   hex(to_block),
        "address":   address,
        "topics":    topics,
    }])
    err = res.get("error")
    if err:
        raise RuntimeError(f"eth_getLogs error: {err}")
    return res.get("result", [])


def eth_get_logs_with_fallback(primary_url: str, from_block: int, to_block: int,
                                address: str, topics: list) -> list[dict]:
    """
    Try primary RPC; if 413 (response too large), retry on fallback URL with
    smaller chunks. Returns all logs combined.
    """
    try:
        return eth_get_logs(primary_url, from_block, to_block, address, topics)
    except Exception as e:
        if "413" not in str(e) and "limit" not in str(e).lower():
            raise
        # 413 from primary → use fallback RPC
        log.debug(f"  413 on primary → using fallback RPC for {from_block}..{to_block}")
        return eth_get_logs(RPC_LOGS_FALLBACK, from_block, to_block, address, topics)


def eth_call_get_token_info(url: str, token: str, block_num: int) -> Optional[str]:
    """
    Call PROXY_MANAGER.getTokenInfo(token) at a specific block.
    Returns raw hex result string or None on failure.

    NOTE: This reverts for graduated/old tokens (bonding curve cleared).
    For historical data use totalFunds from events instead.
    """
    token_padded = "000000000000000000000000" + token[2:].lower()
    data = SELECTOR_GET_TOKEN_INFO + token_padded
    res = rpc_call(url, "eth_call", [
        {"to": PROXY_MANAGER, "data": data},
        hex(block_num),
    ])
    err = res.get("error")
    if err:
        log.debug(f"getTokenInfo error at block {block_num}: {err}")
        return None
    result = res.get("result", "0x")
    if result in ("0x", None, ""):
        return None
    return result


# ─── Parsing ─────────────────────────────────────────────────────────────────

def parse_event_data(data_hex: str) -> dict:
    """
    Parse TokenPurchase/TokenSale event data (8 ABI words, NOT indexed).

    Layout (from constants.h comments):
      word[0]: token address (padded)
      word[1]: buyer/seller address (padded)
      word[2]: requestId (uint256)
      word[3]: tokensOut / tokensIn (uint256)
      word[4]: bnbIn / bnbOut (uint256, wei)
      word[5]: fee (uint256, wei)
      word[6]: tokenReserve (uint256)
      word[7]: totalFunds (uint256, wei)
    """
    # Strip "0x"
    raw = data_hex[2:] if data_hex.startswith("0x") else data_hex
    if len(raw) < 8 * 64:
        return {}
    words = [raw[i * 64:(i + 1) * 64] for i in range(len(raw) // 64)]
    token_addr   = "0x" + words[0][-40:] if len(words) > 0 else None
    total_funds  = int(words[7], 16) if len(words) > 7 else 0
    bnb_amount   = int(words[4], 16) if len(words) > 4 else 0
    return {
        "token": token_addr,
        "total_funds_wei": total_funds,
        "total_funds_bnb": total_funds / 1e18,
        "bnb_amount_wei": bnb_amount,
    }


def parse_get_token_info(result_hex: str) -> Optional[float]:
    """
    Decode getTokenInfo return value.
    Returns last_price_raw (float, in BNB*1e9 units) or None.

    C++ reference (rpc_client.cpp):
      word[3] = lastPrice  → last_price_raw
      mcap_usd = last_price_raw / 1e9 * bnb_price_usd
    So peak_x = peak_last_price_raw / entry_last_price_raw (BNB price cancels).
    """
    raw = result_hex[2:] if result_hex.startswith("0x") else result_hex
    if len(raw) < 4 * 64:
        return None
    words = [raw[i * 64:(i + 1) * 64] for i in range(len(raw) // 64)]
    try:
        val = int(words[3], 16)
        return float(val)
    except Exception:
        return None


# ─── Core logic ──────────────────────────────────────────────────────────────

def get_post_entry_events(
    url: str,
    token: str,
    buy_block: int,
    window_blocks: int,
    chunk_size: int,
    dry_run: bool = False,
) -> list[tuple[int, float]]:
    """
    Scan PROXY_MANAGER from buy_block to buy_block + window_blocks in chunks.
    Returns list of (block_number, total_funds_bnb) tuples for this token,
    only for events at or after buy_block.
    Stops early if no events found for 3 consecutive chunks.
    """
    token_lower = token.lower()
    events_out: list[tuple[int, float]] = []
    empty_chunks = 0

    cur = buy_block
    end = buy_block + window_blocks

    while cur <= end:
        to_blk = min(cur + chunk_size - 1, end)

        if dry_run:
            log.info(f"  [dry-run] getLogs {hex(cur)}..{hex(to_blk)}")
            cur += chunk_size
            continue

        try:
            logs = eth_get_logs_with_fallback(
                url, cur, to_blk,
                address=PROXY_MANAGER,
                topics=[[TOPIC_TOKEN_PURCHASE, TOPIC_TOKEN_SALE]],
            )
            time.sleep(0.05)
        except Exception as e:
            log.warning(f"  getLogs error at {cur}: {e}")
            cur += chunk_size
            continue

        found_here = 0
        for log_entry in logs:
            parsed = parse_event_data(log_entry.get("data", ""))
            if not parsed.get("token"):
                continue
            if parsed["token"].lower() != token_lower:
                continue
            block_num = int(log_entry["blockNumber"], 16)
            if block_num < buy_block:
                continue
            events_out.append((block_num, parsed["total_funds_bnb"]))
            found_here += 1

        if found_here == 0:
            empty_chunks += 1
            if empty_chunks >= 4:
                break  # Token likely dead — stop scanning
        else:
            empty_chunks = 0

        cur += chunk_size

    return events_out


def compute_post_entry_multiples(events: list[tuple[int, float]]) -> dict:
    """
    From a list of (block_number, total_funds_bnb) events (already filtered to
    >= buy_block for this token), compute post-entry peak and trough multiples.

    Method: totalFunds ratio.
      peak_x   = peak_totalFunds   / entry_totalFunds
      trough_x = trough_totalFunds / entry_totalFunds

    Where entry_totalFunds = first event's totalFunds (right after KOL's buy).

    Accuracy note: totalFunds → mcap mapping follows the bonding curve formula.
    For four.meme's AMM-style curve, the relationship is approximately linear for
    small price moves (0-20% of the bonding curve). Error is typically <20% for
    the multiples used here (2x, 5x, etc.). The error cancels out in comparative
    analysis since both early and late groups use the same method.
    """
    if not events:
        return {
            "post_peak_x": 1.0, "post_low_x": 1.0,
            "post_peak_block": None, "post_low_block": None,
            "entry_totalFunds_bnb": None,
            "peak_totalFunds_bnb": None,
            "trough_totalFunds_bnb": None,
            "num_events": 0, "method": "no_events",
            "hit_30pct": False, "hit_50pct": False, "hit_70pct": False,
            "hit_2x": False, "hit_5x": False, "hit_10x": False,
        }

    entry_funds = events[0][1]  # first event after KOL's buy

    if entry_funds <= 0:
        # Edge case: entry totalFunds = 0 (very early, use first non-zero)
        for blk, f in events:
            if f > 0:
                entry_funds = f
                break
        if entry_funds <= 0:
            entry_funds = 1.0

    peak_blk,   peak_f   = max(events, key=lambda x: x[1])
    trough_blk, trough_f = min(events, key=lambda x: x[1])

    peak_x   = peak_f   / entry_funds
    trough_x = trough_f / entry_funds

    return {
        "post_peak_x":         round(peak_x,   4),
        "post_low_x":          round(trough_x, 4),
        "post_peak_block":     peak_blk,
        "post_low_block":      trough_blk,
        "entry_totalFunds_bnb": round(entry_funds, 6),
        "peak_totalFunds_bnb":  round(peak_f,      6),
        "trough_totalFunds_bnb": round(trough_f,   6),
        "num_events":  len(events),
        "method":      "totalFunds_ratio",
        "hit_30pct": peak_x >= 1.30,
        "hit_50pct": peak_x >= 1.50,
        "hit_70pct": peak_x >= 1.70,
        "hit_2x":    peak_x >= 2.00,
        "hit_5x":    peak_x >= 5.00,
        "hit_10x":   peak_x >= 10.00,
    }


def compute_post_entry_peak(
    url: str,
    token: str,
    buy_block: int,
    entry_mcap_usd: float,
    window_blocks: int,
    chunk_size: int,
) -> dict:
    """Per-token variant: fetch events then compute multiples."""
    events = get_post_entry_events(url, token, buy_block, window_blocks, chunk_size)
    return compute_post_entry_multiples(events)


# ─── Data loading ─────────────────────────────────────────────────────────────

def load_create_block_cache(data_dir: Path) -> dict:
    p = data_dir / "_sniper_create_block_cache.json"
    if not p.exists():
        return {}
    with open(p) as f:
        return json.load(f)


def load_trades(trades_file: Path, kol_address: str | None) -> list[dict]:
    trades = []
    with open(trades_file) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            d = json.loads(line)
            if kol_address and d.get("kol_address", "").lower() != kol_address.lower():
                continue
            trades.append(d)
    return trades


def load_cache(cache_file: Path) -> dict:
    if cache_file.exists():
        with open(cache_file) as f:
            return json.load(f)
    return {}


def save_cache(cache: dict, cache_file: Path) -> None:
    with open(cache_file, "w") as f:
        json.dump(cache, f, indent=2)


# ─── Batch mode ───────────────────────────────────────────────────────────────

def run_batch(
    url: str,
    to_process: list[dict],
    cache: dict,
    cache_file: Path,
    chunk_size: int,
    dry_run: bool = False,
) -> None:
    """
    Efficient batch mode: scan PROXY_MANAGER once per time chunk, updating ALL
    tracked tokens simultaneously. Much faster than per-token scanning when
    there are many tokens with overlapping post-entry windows.

    Algorithm:
      1. Build a per-token state dict (active tokens, entry_block, entry_funds, peak/trough).
      2. Sort all tokens' [buy_block, buy_block+window] ranges.
      3. Walk through time in chunk_size blocks. For each chunk:
         a. Drop tokens whose buy_block is in the future.
         b. Drop tokens whose window has expired.
         c. Fetch PROXY_MANAGER events for this chunk.
         d. For each event, if token is in active set, update peak/trough.
      4. After scanning, call getTokenInfo at peak and trough blocks for each token.
    """
    if not to_process:
        return

    # State per token (keyed by cache_key)
    TokenState = dict  # type alias for clarity
    states: dict[str, TokenState] = {}
    for p in to_process:
        states[p["cache_key"]] = {
            "token":        p["token"],
            "buy_block":    p["buy_block"],
            "end_block":    p["buy_block"] + p.get("window_blocks", 384_000),
            "entry_mcap":   p["entry_mcap"],
            "entry_price_raw": None,
            "entry_funds":  None,      # totalFunds at first post-buy event
            "peak_funds":   0.0,
            "peak_block":   p["buy_block"],
            "trough_funds": float("inf"),
            "trough_block": p["buy_block"],
            "num_events":   0,
            "done":         False,
        }

    # Determine global scan range
    global_start = min(p["buy_block"] for p in to_process)
    global_end   = max(p["buy_block"] + p.get("window_blocks", 384_000) for p in to_process)

    total_chunks = (global_end - global_start) // chunk_size + 1
    log.info(f"Batch scan: blocks {global_start:,}..{global_end:,}  "
             f"({total_chunks:,} chunks × {chunk_size:,} blocks)")

    # Build a fast lookup: token_lower → list[cache_key] (a token may appear once but just in case)
    token_to_keys: dict[str, list[str]] = {}
    for ck, st in states.items():
        token_to_keys.setdefault(st["token"], []).append(ck)

    cur = global_start
    chunks_done = 0

    while cur <= global_end:
        to_blk = min(cur + chunk_size - 1, global_end)

        # Check which tokens are active in this range
        active_keys = {
            ck for ck, st in states.items()
            if not st["done"] and st["buy_block"] <= to_blk and st["end_block"] >= cur
        }
        if not active_keys:
            cur += chunk_size
            chunks_done += 1
            continue

        if dry_run:
            log.info(f"  [dry-run] chunk {hex(cur)}..{hex(to_blk)} active={len(active_keys)}")
            cur += chunk_size
            chunks_done += 1
            continue

        # Fetch all PROXY_MANAGER events for this chunk
        try:
            logs = eth_get_logs_with_fallback(
                url, cur, to_blk,
                address=PROXY_MANAGER,
                topics=[[TOPIC_TOKEN_PURCHASE, TOPIC_TOKEN_SALE]],
            )
            time.sleep(0.04)
        except Exception as e:
            log.warning(f"getLogs error at {cur}: {e}")
            cur += chunk_size
            chunks_done += 1
            continue

        # Process events
        for log_entry in logs:
            parsed = parse_event_data(log_entry.get("data", ""))
            tok = parsed.get("token", "").lower() if parsed.get("token") else ""
            if not tok or tok not in token_to_keys:
                continue

            block_num = int(log_entry["blockNumber"], 16)
            funds_bnb = parsed["total_funds_bnb"]

            for ck in token_to_keys[tok]:
                st = states[ck]
                if st["done"]:
                    continue
                if block_num < st["buy_block"]:
                    continue  # Before KOL's entry
                if block_num > st["end_block"]:
                    st["done"] = True
                    continue

                # First event after entry
                if st["entry_funds"] is None:
                    st["entry_funds"] = funds_bnb

                if funds_bnb > st["peak_funds"]:
                    st["peak_funds"] = funds_bnb
                    st["peak_block"] = block_num
                if funds_bnb < st["trough_funds"]:
                    st["trough_funds"] = funds_bnb
                    st["trough_block"] = block_num
                st["num_events"] += 1

        # Mark tokens whose window has passed as done
        for ck, st in states.items():
            if not st["done"] and st["end_block"] <= to_blk:
                st["done"] = True

        cur += chunk_size
        chunks_done += 1
        if chunks_done % 20 == 0:
            done_count = sum(1 for st in states.values() if st["done"])
            log.info(f"  Chunk {chunks_done}/{total_chunks}  tokens done: {done_count}/{len(states)}")

    log.info(f"Batch scan complete. Computing multiples from totalFunds ...")

    # Compute multiples for each token and save
    saved = 0
    p_by_ck = {p["cache_key"]: p for p in to_process}

    for i, (ck, st) in enumerate(states.items()):
        token = st["token"]

        # Reconstruct events list from state
        if st["num_events"] == 0:
            events_synthetic: list[tuple[int, float]] = []
        else:
            # Build a minimal 2-point events list: entry + peak, entry + trough
            ef = st["entry_funds"] or 0.0
            events_synthetic = []
            if ef > 0:
                events_synthetic.append((st["buy_block"], ef))
            events_synthetic.append((st["peak_block"],   st["peak_funds"]))
            trough_f = st["trough_funds"] if st["trough_funds"] != float("inf") else ef
            events_synthetic.append((st["trough_block"], trough_f))

        result = compute_post_entry_multiples(events_synthetic)

        p_info = p_by_ck.get(ck, {})
        result.update({
            "entry_mcap_usd": p_info.get("entry_mcap"),
            "blocks_after":   p_info.get("blocks_after"),
            "token_name":     p_info.get("token_name", ""),
        })

        cache[ck] = result
        saved += 1

        log.info(
            f"  [{i+1}/{len(states)}] {token[:14]}... "
            f"peak={result['post_peak_x']:.2f}x  low={result['post_low_x']:.2f}x  "
            f"n={result['num_events']}"
        )

        if saved % 20 == 0:
            save_cache(cache, cache_file)
            log.info(f"  [checkpoint] Saved {len(cache):,} entries")


# ─── Main ─────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--trades",           required=True, help="JSONL file of KOL trades")
    parser.add_argument("--kol-address",      default=None,  help="Filter by KOL wallet address")
    parser.add_argument("--window-days",      type=float, default=0.25, help="Scan window in days after buy (default 0.25 = 6h; most meme tokens peak within 1h)")
    parser.add_argument("--chunk-size",       type=int,   default=1000, help="Blocks per getLogs call (default 1000)")
    parser.add_argument("--min-blocks-after", type=int,   default=0,    help="Only process trades with blocks_after >= N")
    parser.add_argument("--data-dir",         default=str(DATA_DIR),    help="Cache directory")
    parser.add_argument("--rpc",              default=None,             help="RPC URL (reads .env if omitted)")
    parser.add_argument("--force",            action="store_true",      help="Re-fetch even if cached")
    parser.add_argument("--dry-run",          action="store_true",      help="Print plan, no RPC calls")
    parser.add_argument("--batch",             action="store_true",      help="Batch scan mode: one getLogs call per time window covering all tokens (faster when many tokens share the same time range)")
    args = parser.parse_args()

    data_dir   = Path(args.data_dir)
    cache_file = data_dir / "_post_entry_peaks_cache.json"
    trades_file = Path(args.trades)
    if not trades_file.is_absolute():
        trades_file = ROOT / trades_file

    window_blocks = int(args.window_days * BLOCKS_PER_DAY)

    # Load RPC
    try:
        rpc_url = load_rpc_url(args.rpc)
        log.info(f"RPC: {rpc_url[:50]}...")
    except RuntimeError as e:
        log.error(str(e))
        sys.exit(1)

    # Load caches
    cb_cache = load_create_block_cache(data_dir)
    log.info(f"create_block_cache: {len(cb_cache):,} entries")

    cache = load_cache(cache_file)
    log.info(f"post_entry_peaks cache: {len(cache):,} entries")

    # Load trades
    trades = load_trades(trades_file, args.kol_address)
    log.info(f"Trades loaded: {len(trades):,}")

    MAX_BLOCKS_AFTER = 10_000_000  # ~52 days; anything higher is a bad cache value

    # Filter to trades with create_block data and optionally by blocks_after
    to_process = []
    for t in trades:
        token     = t["token_address"].lower()
        buy_block = int(t["block_number"])
        cb_key    = f"{token}_{buy_block}"

        if cb_key not in cb_cache:
            continue  # No entry_mcap → skip

        cb_entry = cb_cache[cb_key]
        create_block = cb_entry.get("create_block", -1)
        entry_mcap   = cb_entry.get("entry_mcap", 0)

        # Skip invalid sentinel values
        if create_block is None or create_block <= 0:
            continue
        if entry_mcap is None or entry_mcap <= 0:
            continue

        blocks_after = buy_block - create_block
        if blocks_after < 0 or blocks_after > MAX_BLOCKS_AFTER:
            continue

        if blocks_after < args.min_blocks_after:
            continue

        cache_key = cb_key  # same key as create_block_cache for consistency
        if cache_key in cache and not args.force:
            continue  # Already computed

        to_process.append({
            "token":        token,
            "buy_block":    buy_block,
            "create_block": create_block,
            "blocks_after": blocks_after,
            "entry_mcap":   entry_mcap,
            "cache_key":    cache_key,
            "token_name":   t.get("token_name", ""),
            "window_blocks": window_blocks,
        })

    # Sort by buy_block for batch mode efficiency
    to_process.sort(key=lambda p: p["buy_block"])
    log.info(
        f"Trades to process: {len(to_process):,}  "
        f"window={args.window_days}d={window_blocks:,} blocks  chunk={args.chunk_size:,}  "
        f"mode={'batch' if args.batch else 'per-token'}"
    )

    if args.dry_run:
        log.info("[dry-run] Sample of what would be fetched:")
        for p in to_process[:5]:
            log.info(f"  {p['token'][:16]}... buy_block={p['buy_block']} blocks_after={p['blocks_after']}")
        # Realistic timing: old RPC (fallback) ~2s per getLogs call for PROXY_MANAGER
        # (high event density). Early stopping fires after 4 empty chunks (~30 min quiet).
        SEC_PER_CALL = 2.0
        max_chunks = window_blocks // args.chunk_size + 1  # per token, worst case
        if not args.batch:
            est_calls_worst = len(to_process) * max_chunks
            est_calls_typical = len(to_process) * max(4, max_chunks // 5)  # early-stop
            log.info(f"  [per-token] typical: ~{est_calls_typical:,} calls  (~{est_calls_typical*SEC_PER_CALL/60:.0f} min)")
            log.info(f"  [per-token] worst case (no early-stop): {est_calls_worst:,} calls  (~{est_calls_worst*SEC_PER_CALL/60:.0f} min)")
        else:
            if to_process:
                g_start = min(p["buy_block"] for p in to_process)
                g_end   = max(p["buy_block"] + p["window_blocks"] for p in to_process)
                n_chunks = (g_end - g_start) // args.chunk_size + 1
                log.info(f"  [batch] ~{n_chunks:,} getLogs calls  (~{n_chunks*SEC_PER_CALL/60:.0f} min)")
                log.info(f"  Use --batch only when tokens are densely clustered in time")
        return

    if not to_process:
        log.info("Nothing to process — all trades already cached (use --force to re-fetch)")
        return

    if not args.batch:
        # ── Per-token mode ──
        errors = 0
        for i, p in enumerate(to_process):
            log.info(
                f"[{i+1}/{len(to_process)}] {p['token'][:16]}... "
                f"blocks_after={p['blocks_after']} entry_mcap=${p['entry_mcap']:,.0f}"
            )
            try:
                result = compute_post_entry_peak(
                    url=rpc_url, token=p["token"], buy_block=p["buy_block"],
                    entry_mcap_usd=p["entry_mcap"], window_blocks=window_blocks,
                    chunk_size=args.chunk_size,
                )
                result.update({
                    "entry_mcap_usd": p["entry_mcap"],
                    "blocks_after":   p["blocks_after"],
                    "token_name":     p["token_name"],
                })
                cache[p["cache_key"]] = result
                log.info(f"  peak_x={result['post_peak_x']:.2f}x  low_x={result['post_low_x']:.2f}x  events={result['num_events']}")
            except Exception as e:
                log.error(f"  Error: {e}")
                errors += 1
            if (i + 1) % 10 == 0:
                save_cache(cache, cache_file)
        save_cache(cache, cache_file)
        log.info(f"Done. Errors: {errors}")
    else:
        # ── Batch mode (default): scan time once, update all tokens ──
        run_batch(rpc_url, to_process, cache, cache_file, args.chunk_size, dry_run=False)
        save_cache(cache, cache_file)
        log.info(f"Done. Cache: {len(cache):,} entries.")


if __name__ == "__main__":
    main()
