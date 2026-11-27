#!/usr/bin/env python3
"""
Step 4: Compute peak/low labels via GLOBAL BATCH getLogs scan.

Instead of per-token getLogs (23 calls × 1226 tokens = ~28k calls, 15h+),
this does ONE pass over all blocks, distributing events to each token's
24-hour window simultaneously.

~1000 getLogs calls total → ~35 minutes.

For tokens that appear to have graduated (bonding curve hit ~26 BNB),
checks DexScreener for current DEX pair FDV to augment peak.

Labels added per row:
    peak_mcap_usd, low_mcap_usd
    peak_x, low_x  (vs signal_entry_mcap_usd)
    hit_1_3x, hit_1_5x, hit_2x, hit_3x, hit_5x
    graduated

Resume-safe: tokens already in output are skipped.

Usage:
    python3 scripts/04_compute_peaks.py [--hours 24]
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
from curl_cffi import requests as cffi_req

ROOT   = Path(__file__).parent.parent
CONFIG = ROOT / "config"
RAW    = ROOT / "data" / "raw"

sys.path.insert(0, str(CONFIG))
import env as _env
_env.load_env()

RPC_URL = _env.get("QUICK_NODE_BSC_RPC") or _env.get("QUICKNODE_RPC_URL")

# ── constants ──────────────────────────────────────────────────────────────────
PROXY_MANAGER  = "0x5c952063c7fc8610FFDB798152D69F0B9550762b"
TOPIC_PURCHASE = "0x7db52723a3b2cdd6164364b3b766e65e540d7be48ffa89582956d8eaebe62942"
TOPIC_SALE     = "0x0a5575b3648bae2210cee56bf33254cc1ddfbc7bf637c0af2ac18b14fb1bae19"
CHUNK_SIZE     = 9000
BLOCKS_PER_DAY = 190_887
VIRTUAL_BNB    = 4.34
MAX_CURVE_BNB  = 26.4    # graduation threshold
GRAD_THRESHOLD = 24.0    # totalFunds > this → likely graduating/graduated
HIT_LEVELS     = [1.3, 1.5, 2.0, 3.0, 5.0]


def rpc(method: str, params: list, timeout: int = 30) -> Any:
    for attempt in range(4):
        try:
            r = requests.post(
                RPC_URL,
                json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                timeout=timeout,
            )
            d = r.json()
            if "error" in d:
                raise RuntimeError(d["error"]["message"])
            return d.get("result")
        except Exception as e:
            if attempt == 3:
                raise
            time.sleep(2 ** attempt)


def bc_mcap(funds_bnb: float, bnb_usd: float) -> float:
    return ((VIRTUAL_BNB + funds_bnb) ** 2 / VIRTUAL_BNB) * bnb_usd


def batch_scan_peaks(
    todo_rows: list[dict],
    top_block: int,
    scan_hours: int = 24,
) -> dict[str, dict]:
    """
    Global batch scan: one getLogs sweep over the entire block range,
    distributing events to each token's time window simultaneously.

    Returns {token_addr: {"mcaps": [...], "max_funds": float}} for each token.
    """
    scan_blocks = int(scan_hours * BLOCKS_PER_DAY / 24)

    # Build lookup: token_addr_lower -> (kol2_block, scan_end_block, bnb_usd, signal_mcap)
    token_info: dict[str, tuple] = {}
    for row in todo_rows:
        addr  = row["token_address"].lower()
        kol2  = row["kol2_buy_block"]
        bnb   = float(row.get("bnb_price_usd") or 600.0)
        smcap = float(row.get("signal_entry_mcap_usd") or 0)
        token_info[addr] = (kol2, min(top_block, kol2 + scan_blocks), bnb, smcap)

    if not token_info:
        return {}

    # Scan range: min kol2_block → max scan_end_block
    global_start = min(v[0] for v in token_info.values())
    global_end   = max(v[1] for v in token_info.values())

    # Build a sorted list of (kol2_block, scan_end, addr) for quick range lookup
    # We can't easily do range intersections with a simple dict, so we keep the full dict
    # and just check each matching event against its token's window.

    # Output accumulators
    results: dict[str, dict] = {addr: {"mcaps": [], "max_funds": 0.0}
                                  for addr in token_info}

    total_chunks = (global_end - global_start) // CHUNK_SIZE + 1
    print(f"Batch scan: {global_start:,} → {global_end:,}  ({total_chunks} chunks)")

    cur        = global_start
    chunk_num  = 0
    t0         = time.time()
    tokens_hit = set()

    while cur <= global_end:
        end = min(cur + CHUNK_SIZE - 1, global_end)

        # Only call getLogs if at least one token's window overlaps this chunk
        active = {addr: info for addr, info in token_info.items()
                  if info[0] <= end and info[1] >= cur}

        if active:
            try:
                logs = rpc("eth_getLogs", [{
                    "address":   PROXY_MANAGER,
                    "topics":    [[TOPIC_PURCHASE, TOPIC_SALE]],
                    "fromBlock": hex(cur),
                    "toBlock":   hex(end),
                }])

                for log in (logs or []):
                    data = log.get("data", "")
                    if data.startswith("0x"):
                        data = data[2:]
                    if len(data) < 8 * 64:
                        continue
                    log_token = "0x" + data[24:64]
                    lt = log_token.lower()
                    if lt not in active:
                        continue
                    info = active[lt]
                    block_num = int(log["blockNumber"], 16)
                    if block_num < info[0] or block_num > info[1]:
                        continue
                    try:
                        total_funds = int(data[448:512], 16) / 1e18
                        if total_funds > 30.0:
                            continue  # sanity: not a real bonding curve event
                        mcap = bc_mcap(total_funds, info[2])
                        results[lt]["mcaps"].append(mcap)
                        if total_funds > results[lt]["max_funds"]:
                            results[lt]["max_funds"] = total_funds
                        tokens_hit.add(lt)
                    except (ValueError, IndexError):
                        continue
            except Exception as e:
                print(f"  [rpc warn] chunk {chunk_num}: {e}")

        cur += CHUNK_SIZE
        chunk_num += 1

        if chunk_num % 100 == 0:
            elapsed = time.time() - t0
            rate = chunk_num / elapsed
            eta = (total_chunks - chunk_num) / rate if rate > 0 else 0
            print(f"  [{chunk_num:>4}/{total_chunks}]  tokens_with_data={len(tokens_hit)}"
                  f"  rate={rate:.1f} chunks/s  ETA={eta/60:.1f}m")

        time.sleep(0.02)

    return results


def check_dexscreener(token_addr: str) -> tuple[bool, float]:
    """Returns (graduated, best_fdv_usd). graduated=True if real DEX pair found."""
    url = f"https://api.dexscreener.com/latest/dex/tokens/{token_addr.lower()}"
    try:
        r = cffi_req.get(url, timeout=10, impersonate="chrome120")
        if r.status_code != 200:
            return False, 0.0
        pairs = r.json().get("pairs") or []
    except Exception:
        return False, 0.0

    graduated = [
        p for p in pairs
        if p.get("chainId", "").lower() == "bsc"
        and not str(p.get("pairAddress", "")).endswith(":4meme")
        and str(p.get("dexId", "")).lower() not in ("four.meme", "fourmeme")
    ]
    if not graduated:
        return False, 0.0

    best_fdv = max(
        float((p.get("liquidity") or {}).get("usd") or 0) for p in graduated
    )
    # Use fdv if available, fallback to liquidity
    for p in graduated:
        fdv = float(p.get("fdv") or 0)
        if fdv > best_fdv:
            best_fdv = fdv

    return True, best_fdv


def compute_labels(row: dict, scan_result: dict, top_block: int) -> dict:
    """Compute peak/low labels from batch scan result + optional DexScreener check."""
    addr        = row["token_address"].lower()
    signal_mcap = float(row.get("signal_entry_mcap_usd") or 0)
    bnb_usd     = float(row.get("bnb_price_usd") or 600.0)

    if signal_mcap <= 0:
        return {
            "peak_mcap_usd": 0.0, "low_mcap_usd": 0.0,
            "peak_x": 0.0, "low_x": 0.0,
            "hit_1_3x": 0, "hit_1_5x": 0,
            "hit_2x":   0, "hit_3x":   0, "hit_5x": 0,
            "graduated": False,
        }

    res = scan_result.get(addr, {"mcaps": [], "max_funds": 0.0})
    all_mcaps = list(res["mcaps"])
    max_funds = res["max_funds"]
    graduated = False

    # Check DexScreener only if token approached graduation threshold
    # or if max_mcap_30m is very high (enrichment hint)
    max_mcap_hint = float(row.get("max_mcap_30m") or 0)
    graduation_mcap = bc_mcap(MAX_CURVE_BNB, bnb_usd)
    likely_grad = (max_funds >= GRAD_THRESHOLD
                   or max_mcap_hint >= 0.85 * graduation_mcap)

    if likely_grad:
        try:
            graduated, dex_fdv = check_dexscreener(row["token_address"])
            time.sleep(0.3)
            if graduated and dex_fdv > 0:
                all_mcaps.append(dex_fdv)
        except Exception:
            pass

    # Include signal_mcap itself (minimum floor)
    all_mcaps.append(signal_mcap)
    # Include max_mcap_30m from step 3 if available
    if max_mcap_hint > 0:
        all_mcaps.append(max_mcap_hint)

    peak = max(all_mcaps)
    low  = min(all_mcaps)
    peak = max(peak, signal_mcap)
    low  = min(low,  signal_mcap)

    peak_x = peak / signal_mcap
    low_x  = low  / signal_mcap

    def hit_key(lv: float) -> str:
        return f"hit_{str(lv).replace('.','_')}x"

    return {
        "peak_mcap_usd": round(peak, 2),
        "low_mcap_usd":  round(low, 2),
        "peak_x":        round(peak_x, 4),
        "low_x":         round(low_x, 4),
        **{hit_key(lv): (1 if peak_x >= lv else 0) for lv in HIT_LEVELS},
        "graduated":     graduated,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hours", type=int, default=24,
                    help="Scan window in hours per token (default 24)")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    in_path  = RAW / "signals_enriched.jsonl"
    out_path = RAW / "signals_peaks.jsonl"

    if not in_path.exists():
        print(f"ERROR: {in_path} not found. Run 03_enrich_rpc.py first.")
        sys.exit(1)

    # Current block
    try:
        top_block = int(rpc("eth_blockNumber", []), 16)
        print(f"Current BSC block: {top_block:,}")
    except Exception as e:
        print(f"WARNING: can't get current block: {e}")
        top_block = 90_800_000

    # Resume: load already-done tokens
    existing: set[str] = set()
    done_rows: list[dict] = []
    if out_path.exists() and not args.force:
        with open(out_path) as f:
            for line in f:
                s = line.strip()
                if s:
                    r = json.loads(s)
                    existing.add(r["token_address"])
                    done_rows.append(r)
        print(f"Resuming: {len(existing)} already labeled")

    # Load all enriched rows
    all_rows: list[dict] = []
    with open(in_path) as f:
        for line in f:
            s = line.strip()
            if s:
                all_rows.append(json.loads(s))

    todo = [r for r in all_rows if r["token_address"] not in existing
            and float(r.get("signal_entry_mcap_usd") or 0) > 0]
    skip_no_mcap = [r for r in all_rows if r["token_address"] not in existing
                    and float(r.get("signal_entry_mcap_usd") or 0) <= 0]

    print(f"Total enriched: {len(all_rows)}  |  Already done: {len(existing)}")
    print(f"To label: {len(todo)}  |  Skip (no mcap): {len(skip_no_mcap)}")

    if not todo and not skip_no_mcap:
        print("Nothing to do.")
        return

    # ── Phase 1: Global batch scan ────────────────────────────────────────────
    scan_results: dict[str, dict] = {}
    if todo:
        print(f"\n=== Phase 1: Batch getLogs scan ({args.hours}h window per token) ===")
        scan_results = batch_scan_peaks(todo, top_block, scan_hours=args.hours)
        print(f"Batch scan complete. Tokens with events: {sum(1 for v in scan_results.values() if v['mcaps'])}")

    # ── Phase 2: Compute labels + write output ────────────────────────────────
    print(f"\n=== Phase 2: Compute labels + DexScreener for near-graduated tokens ===")
    hit15_count = 0
    grad_count  = 0

    # Write zero-mcap rows directly (will be dropped in step 5)
    zero_labels = {
        "peak_mcap_usd": 0.0, "low_mcap_usd": 0.0,
        "peak_x": 0.0, "low_x": 0.0,
        "hit_1_3x": 0, "hit_1_5x": 0,
        "hit_2x": 0, "hit_3x": 0, "hit_5x": 0,
        "graduated": False,
    }

    with open(out_path, "a") as out_f:
        # Zero-mcap rows
        for row in skip_no_mcap:
            out_f.write(json.dumps({**row, **zero_labels}, ensure_ascii=False) + "\n")
            out_f.flush()

        # Label todo rows
        for i, row in enumerate(todo):
            labels = compute_labels(row, scan_results, top_block)
            out_row = {**row, **labels}
            out_f.write(json.dumps(out_row, ensure_ascii=False) + "\n")
            out_f.flush()

            if labels.get("hit_1_5x"):
                hit15_count += 1
            if labels.get("graduated"):
                grad_count += 1

            if (i + 1) % 50 == 0 or i < 3:
                px = labels.get("peak_x", 0)
                gr = "GRAD" if labels.get("graduated") else "curve"
                print(f"  [{i+1:>4}/{len(todo)}] {row['token_address'][:12]}  "
                      f"peak_x={px:.2f}  {gr}  "
                      f"(1.5x={100*hit15_count/max(i+1,1):.0f}%)")

    total_done = len(existing) + len(todo) + len(skip_no_mcap)
    print(f"\n=== DONE === total={total_done}  labeled={len(todo)}  "
          f"graduated={grad_count}  1.5x_rate={100*hit15_count/max(len(todo),1):.0f}%")
    print(f"→ {out_path}")


if __name__ == "__main__":
    main()
