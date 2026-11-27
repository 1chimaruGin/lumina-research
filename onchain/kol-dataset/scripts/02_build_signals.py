#!/usr/bin/env python3
"""
Step 2: Group KOL trades by token, find multi-KOL signals, get create_block via RPC.

Input:  data/raw/kol_trades.jsonl
Output: data/raw/signals_raw.jsonl

For each token where ≥2 unique KOLs bought:
  - Sort buys by block_number → assign kol1, kol2, kol3...
  - Get create_block via eth_getLogs (first PROXY_MANAGER event for this token)
  - Derive combo, delta_blocks, age_blocks_at_entry

Resume-safe: tokens already in signals_raw.jsonl are skipped.

Usage:
    python3 scripts/02_build_signals.py [--min-kols 2]
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

import requests

ROOT   = Path(__file__).parent.parent
CONFIG = ROOT / "config"
RAW    = ROOT / "data" / "raw"

sys.path.insert(0, str(CONFIG))
import env as _env
_env.load_env()

RPC_URL      = _env.get("QUICK_NODE_BSC_RPC") or _env.get("QUICKNODE_RPC_URL")
START_BLOCK  = 81_552_547
PROXY_MANAGER = "0x5c952063c7fc8610FFDB798152D69F0B9550762b"
RPC_DELAY    = 0.05   # seconds between RPC calls


def rpc(method: str, params: list, timeout: int = 30) -> Any:
    r = requests.post(
        RPC_URL,
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
        timeout=timeout,
    )
    d = r.json()
    if "error" in d:
        raise RuntimeError(d["error"]["message"])
    return d.get("result")


def get_create_block(token_addr: str, near_block: int) -> int:
    """
    Find the block when this token first appeared on PROXY_MANAGER.
    Strategy: search backwards from near_block in 9000-block chunks.
    The create_block is the block of the very first TokenPurchase or TokenSale
    event for this token — or 1 block before kol1_buy_block as a safe fallback.
    """
    token_lower  = token_addr.lower()
    token_padded = "0x" + "0" * 24 + token_lower[2:]

    # Search window: start from near_block - 9000 going back up to 3 chunks
    for chunk_i in range(5):
        end_blk   = near_block - chunk_i * 9000
        start_blk = max(START_BLOCK, end_blk - 9000)
        if end_blk < START_BLOCK:
            break

        for topic in [
            "0x7db52723a3b2cdd6164364b3b766e65e540d7be48ffa89582956d8eaebe62942",  # Purchase
            "0x0a5575b3648bae2210cee56bf33254cc1ddfbc7bf637c0af2ac18b14fb1bae19",  # Sale
        ]:
            try:
                logs = rpc("eth_getLogs", [{
                    "address":   PROXY_MANAGER,
                    "topics":    [topic],
                    "fromBlock": hex(start_blk),
                    "toBlock":   hex(end_blk),
                }])
                time.sleep(RPC_DELAY)
            except Exception:
                time.sleep(1)
                continue

            for log in (logs or []):
                data = log.get("data", "")
                if data.startswith("0x"):
                    data = data[2:]
                if len(data) < 64:
                    continue
                log_token = "0x" + data[24:64]
                if log_token.lower() == token_lower:
                    blk = int(log["blockNumber"], 16)
                    # Keep searching to find the EARLIEST block
                    # Return this as a candidate but continue to earlier chunks
                    return blk  # first hit in earliest chunk = create block

    # Fallback: 1 block before kol1 buy
    return max(START_BLOCK, near_block - 1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--min-kols", type=int, default=2)
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    trades_path  = RAW / "kol_trades.jsonl"
    signals_path = RAW / "signals_raw.jsonl"

    if not trades_path.exists():
        print(f"ERROR: {trades_path} not found. Run 01_fetch_trades.py first.")
        sys.exit(1)

    # Load existing signals for resume
    existing: set[str] = set()
    if signals_path.exists() and not args.force:
        with open(signals_path) as f:
            for line in f:
                s = line.strip()
                if s:
                    r = json.loads(s)
                    existing.add(r["token_address"])
        print(f"Resuming: {len(existing)} tokens already processed")

    # Load all trades
    print(f"Loading trades from {trades_path}...")
    trades: list[dict] = []
    with open(trades_path) as f:
        for line in f:
            s = line.strip()
            if s:
                trades.append(json.loads(s))
    print(f"  {len(trades)} trades loaded")

    # Group by token
    by_token: dict[str, list[dict]] = defaultdict(list)
    for t in trades:
        by_token[t["token_address"]].append(t)

    # Filter: ≥ min-kols unique KOL wallets
    multi_kol = {
        addr: sorted(buys, key=lambda x: x["block_number"])
        for addr, buys in by_token.items()
        if len({b["kol_address"] for b in buys}) >= args.min_kols
    }
    print(f"  Tokens with ≥{args.min_kols} unique KOLs: {len(multi_kol)}")

    # Sort by earliest kol1 block for determinism
    tokens_sorted = sorted(multi_kol.items(), key=lambda x: x[1][0]["block_number"])

    written = 0
    skipped = 0

    with open(signals_path, "a") as out_f:
        for token_addr, buys in tokens_sorted:
            if token_addr in existing:
                skipped += 1
                continue

            # Deduplicate by kol_address — keep first buy per KOL
            seen_kols: dict[str, dict] = {}
            for b in buys:
                if b["kol_address"] not in seen_kols:
                    seen_kols[b["kol_address"]] = b
            kol_buys = sorted(seen_kols.values(), key=lambda x: x["block_number"])

            if len(kol_buys) < args.min_kols:
                continue

            kol1 = kol_buys[0]
            kol2 = kol_buys[1]
            kol3 = kol_buys[2] if len(kol_buys) > 2 else None

            # Get create_block
            try:
                create_block = get_create_block(token_addr, kol1["block_number"])
            except Exception as e:
                print(f"  WARNING: get_create_block failed for {token_addr}: {e}")
                create_block = max(START_BLOCK, kol1["block_number"] - 1)

            age_blocks = max(0, kol2["block_number"] - create_block)
            delta_k1k2 = kol2["block_number"] - kol1["block_number"]

            row = {
                "token_address":         token_addr,
                "token_name":            kol1.get("token_name") or kol2.get("token_name") or "",
                "create_block":          create_block,
                "kol_count":             len(kol_buys),
                # KOL1
                "kol1_name":             kol1["kol_name"],
                "kol1_address":          kol1["kol_address"],
                "kol1_buy_block":        kol1["block_number"],
                "kol1_buy_tx":           kol1["tx_hash"],
                "kol1_block_timestamp":  kol1.get("block_timestamp", ""),
                # KOL2
                "kol2_name":             kol2["kol_name"],
                "kol2_address":          kol2["kol_address"],
                "kol2_buy_block":        kol2["block_number"],
                "kol2_buy_tx":           kol2["tx_hash"],
                # KOL3 (optional)
                "kol3_name":             kol3["kol_name"] if kol3 else "",
                "kol3_buy_block":        kol3["block_number"] if kol3 else 0,
                # Derived
                "combo_k1k2":            f"{kol1['kol_name']}→{kol2['kol_name']}",
                "kol1_kol2_delta_blocks": delta_k1k2,
                "age_blocks_at_entry":   age_blocks,
                # All KOL buys (for reference)
                "all_kol_buys": [
                    {"name": b["kol_name"], "block": b["block_number"], "tx": b["tx_hash"]}
                    for b in kol_buys
                ],
            }

            out_f.write(json.dumps(row, ensure_ascii=False) + "\n")
            written += 1

            if written % 50 == 0:
                print(f"  {written} signals written ({token_addr[:10]}... create={create_block})")

    print(f"\n=== DONE ===")
    print(f"Written: {written}  |  Skipped (already done): {skipped}")
    print(f"→ {signals_path}")


if __name__ == "__main__":
    main()
