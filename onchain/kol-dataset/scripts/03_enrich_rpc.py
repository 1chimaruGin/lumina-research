#!/usr/bin/env python3
"""
Step 3: RPC enrichment — entry mcaps, micro-structure between KOL1→KOL2, post-signal price path.

Input:  data/raw/signals_raw.jsonl
Output: data/raw/signals_enriched.jsonl

All features are derived from a single eth_getLogs scan of PROXY_MANAGER events
for each token over the window [create_block, kol2_block + 620].

No nulls: if a value can't be computed, it gets a safe default (0.0 / 0).

Resume-safe: tokens already in output are skipped.

Usage:
    python3 scripts/03_enrich_rpc.py [--workers 1]
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Optional

import requests

ROOT   = Path(__file__).parent.parent
CONFIG = ROOT / "config"
RAW    = ROOT / "data" / "raw"

sys.path.insert(0, str(CONFIG))
import env as _env
_env.load_env()

RPC_URL       = _env.get("QUICK_NODE_BSC_RPC") or _env.get("QUICKNODE_RPC_URL")
MORALIS_KEY   = _env.get("MORALIS_API_KEY")
MORALIS_BASE  = "https://deep-index.moralis.io/api/v2.2"

# ── four.meme constants ────────────────────────────────────────────────────────
PROXY_MANAGER  = "0x5c952063c7fc8610FFDB798152D69F0B9550762b"
TOPIC_PURCHASE = "0x7db52723a3b2cdd6164364b3b766e65e540d7be48ffa89582956d8eaebe62942"
TOPIC_SALE     = "0x0a5575b3648bae2210cee56bf33254cc1ddfbc7bf637c0af2ac18b14fb1bae19"
VIRTUAL_BNB    = 4.34
MAX_CURVE_BNB  = 26.4       # graduation threshold
BLOCKS_PER_MIN = 20         # ~3s per block
CHUNK_SIZE     = 9000       # QuickNode limit
WBNB           = "0xbb4cdb9cbd36b01bd1cbaebf2de08d9173bc095c"

# Daily BNB price cache {day_key: price_usd}
_bnb_price_cache: dict[str, float] = {}


# ── RPC ────────────────────────────────────────────────────────────────────────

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
                msg = d["error"]["message"]
                if "range" in msg.lower() or "block" in msg.lower():
                    raise ValueError(msg)
                raise RuntimeError(msg)
            return d.get("result")
        except ValueError:
            raise
        except Exception as e:
            if attempt == 3:
                raise
            time.sleep(2 ** attempt)


def get_logs_chunked(from_block: int, to_block: int,
                     topics: list, address: str = PROXY_MANAGER) -> list[dict]:
    """eth_getLogs in CHUNK_SIZE-block slices."""
    all_logs: list[dict] = []
    cur = from_block
    while cur <= to_block:
        end = min(cur + CHUNK_SIZE - 1, to_block)
        try:
            logs = rpc("eth_getLogs", [{
                "address":   address,
                "topics":    topics,
                "fromBlock": hex(cur),
                "toBlock":   hex(end),
            }])
            if logs:
                all_logs.extend(logs)
        except Exception as e:
            print(f"    [rpc warn] get_logs_chunked {cur}-{end}: {e}")
        cur = end + 1
        if cur <= to_block:
            time.sleep(0.05)
    return all_logs


# ── Moralis helpers ────────────────────────────────────────────────────────────

def moralis_get(path: str, params: dict, timeout: int = 30) -> dict:
    headers = {"X-API-Key": MORALIS_KEY, "Accept": "application/json"}
    url = MORALIS_BASE + path
    for attempt in range(4):
        try:
            r = requests.get(url, headers=headers, params=params, timeout=timeout)
            if r.status_code == 429:
                wait = int(r.headers.get("Retry-After", "5"))
                time.sleep(wait)
                continue
            r.raise_for_status()
            return r.json()
        except Exception as e:
            if attempt == 3:
                raise
            time.sleep(2 ** attempt)
    raise RuntimeError(f"moralis_get failed: {path}")


def get_bnb_price(block: int) -> float:
    """Get BNB/USD price at given block, cached by day (28800 blocks/day)."""
    day_key = str(block // 28800)
    if day_key in _bnb_price_cache:
        return _bnb_price_cache[day_key]

    # representative block for this day
    rep_block = (block // 28800) * 28800 + 14400

    try:
        data = moralis_get(
            f"/{WBNB}/price",
            {"chain": "bsc", "to_block": str(rep_block)},
        )
        price = float(data.get("usdPrice") or 0)
        if price > 0:
            _bnb_price_cache[day_key] = price
            return price
    except Exception:
        pass

    # Fallback to nearby cached day
    if _bnb_price_cache:
        return list(_bnb_price_cache.values())[-1]
    return 600.0   # hard fallback


# ── bonding curve helpers ──────────────────────────────────────────────────────

def bc_mcap(funds_bnb: float, bnb_usd: float) -> float:
    return ((VIRTUAL_BNB + funds_bnb) ** 2 / VIRTUAL_BNB) * bnb_usd


def parse_event(data_hex: str, token_lower: str) -> Optional[dict]:
    """
    Parse a PROXY_MANAGER ABI-encoded event (TokenPurchase or TokenSale).
    Returns dict or None if not matching token.

    ABI layout (each field 32 bytes = 64 hex chars):
      [0]  token address (padded)
      [1]  buyer/seller address
      [2]  requestId
      [3]  tokensOut / tokensIn
      [4]  bnbIn / bnbOut
      [5]  fee
      [6]  tokenReserve
      [7]  totalFunds  ← BNB in curve after trade
    """
    if data_hex.startswith("0x"):
        data_hex = data_hex[2:]
    if len(data_hex) < 8 * 64:
        return None

    log_token = "0x" + data_hex[24:64]   # field[0] last 20B
    if log_token.lower() != token_lower:
        return None

    try:
        buyer_seller = "0x" + data_hex[88:128]   # field[1] last 20B
        bnb_amount   = int(data_hex[256:320], 16) / 1e18  # field[4]
        total_funds  = int(data_hex[448:512], 16) / 1e18  # field[7]
        return {
            "participant": buyer_seller.lower(),
            "bnb":         bnb_amount,
            "funds":       total_funds,
        }
    except (ValueError, IndexError):
        return None


# ── main enrichment ────────────────────────────────────────────────────────────

def enrich_signal(row: dict, top_block: int) -> dict:
    """Enrich one signal row. Returns enriched dict."""
    addr         = row["token_address"]
    token_lower  = addr.lower()
    kol1_block   = row["kol1_buy_block"]
    kol2_block   = row["kol2_buy_block"]
    create_block = row.get("create_block") or max(1, kol1_block - 1)

    bnb_usd = get_bnb_price(kol2_block)
    time.sleep(0.05)  # small delay after Moralis call

    # ── Scan events in two windows: around KOL1 buy + around KOL2 buy+30m ────
    # Never scan the full gap between KOL1 and KOL2 if they're far apart.
    # Micro-structure features (buy_count_k1k2) require KOL1→KOL2 window scan,
    # but only if delta is reasonable (≤ 2 days ≈ 57,600 blocks).
    MAX_MICRO_BLOCKS = 2 * 28800  # 2 days

    delta_k1k2 = kol2_block - kol1_block
    kol1_window_end = min(kol2_block, kol1_block + 50)  # tight around KOL1 for entry mcap

    # Window 1: around KOL1 buy (for kol1_entry_mcap)
    w1_start = max(1, kol1_block - 3)
    w1_end   = kol1_window_end

    # Window 2: around KOL2 buy + 30 min post (for signal mcap + micro + post-signal)
    if delta_k1k2 <= MAX_MICRO_BLOCKS:
        # Close enough: scan full KOL1→KOL2 gap for micro-structure
        w2_start = max(1, kol1_block - 3)
    else:
        # Too far: only scan around KOL2 (micro-structure features will be 0)
        w2_start = max(1, kol2_block - 3)
    w2_end = min(top_block, kol2_block + BLOCKS_PER_MIN * 30)

    # Collect events
    purchase_events: list[tuple[int, dict]] = []
    sale_events:     list[tuple[int, dict]] = []

    # Scan windows (deduplicate if they overlap)
    windows: list[tuple[int, int]] = []
    if delta_k1k2 <= MAX_MICRO_BLOCKS:
        windows = [(w2_start, w2_end)]  # one pass covers both KOL buys
    else:
        windows = [(w1_start, w1_end), (w2_start, w2_end)]  # two small passes

    for topic, evt_list in [
        (TOPIC_PURCHASE, purchase_events),
        (TOPIC_SALE,     sale_events),
    ]:
        for (ws, we) in windows:
            logs = get_logs_chunked(ws, we, [topic])
            for log in logs:
                blk  = int(log["blockNumber"], 16)
                data = log.get("data", "")
                ev   = parse_event(data, token_lower)
                if ev:
                    evt_list.append((blk, ev))

    # All events sorted by block
    all_events: list[tuple[int, str, dict]] = (
        [(b, "buy",  e) for b, e in purchase_events] +
        [(b, "sell", e) for b, e in sale_events]
    )
    all_events.sort(key=lambda x: x[0])

    if not all_events:
        # No PROXY_MANAGER events = not a real four.meme bonding curve token
        # Mark as zero so step 5 drops it
        return {**row,
                "bnb_price_usd": bnb_usd,
                "entry_mcap_usd": 0.0,
                "signal_entry_mcap_usd": 0.0,
                **_zero_enrichment()}

    # ── Sanity check: real four.meme tokens never exceed 26.4 BNB in curve ───
    max_funds = max(ev["funds"] for _, _, ev in all_events)
    if max_funds > 30.0:
        # Not a real bonding curve token — garbage data
        return {**row,
                "bnb_price_usd": bnb_usd,
                "entry_mcap_usd": 0.0,
                "signal_entry_mcap_usd": 0.0,
                **_zero_enrichment()}

    # ── Derive entry mcaps ────────────────────────────────────────────────────
    def mcap_at_block(target: int) -> float:
        """Last bc_mcap from events at or before target block."""
        last_funds = None
        for blk, _, ev in all_events:
            if blk <= target:
                last_funds = ev["funds"]
            else:
                break
        if last_funds is None:
            # no events before this block — use first available
            last_funds = all_events[0][2]["funds"]
        return bc_mcap(last_funds, bnb_usd)

    entry_mcap  = mcap_at_block(kol1_block)    # at KOL1 buy
    signal_mcap = mcap_at_block(kol2_block)    # at KOL2 buy (= signal_entry_mcap_usd)

    price_ratio = signal_mcap / entry_mcap if entry_mcap > 0 else 1.0

    # bonding curve pct at KOL2 block
    bc_funds_at_kol2 = 0.0
    for blk, _, ev in all_events:
        if blk <= kol2_block:
            bc_funds_at_kol2 = ev["funds"]
    bonding_curve_pct = min(1.0, bc_funds_at_kol2 / MAX_CURVE_BNB) if MAX_CURVE_BNB > 0 else 0.0

    # ── KOL notional (from event bnb amounts) ─────────────────────────────────
    kol1_buy_usd = 0.0
    kol2_buy_usd = 0.0
    kol1_addr_low = row["kol1_address"].lower()
    kol2_addr_low = row["kol2_address"].lower()
    for blk, kind, ev in all_events:
        if kind == "buy":
            p = ev["participant"]
            if p == kol1_addr_low and abs(blk - kol1_block) <= 2:
                kol1_buy_usd = ev["bnb"] * bnb_usd
            if p == kol2_addr_low and abs(blk - kol2_block) <= 2:
                kol2_buy_usd = ev["bnb"] * bnb_usd

    # ── Micro-structure: between KOL1 and KOL2 ───────────────────────────────
    buy_count_k1k2     = 0
    sell_count_k1k2    = 0
    net_bnb_k1k2       = 0.0
    buyers_k1k2: set[str] = set()

    for blk, kind, ev in all_events:
        if kol1_block < blk <= kol2_block:
            if kind == "buy":
                buy_count_k1k2  += 1
                net_bnb_k1k2    += ev["bnb"]
                buyers_k1k2.add(ev["participant"])
            else:
                sell_count_k1k2 += 1
                net_bnb_k1k2    -= ev["bnb"]

    unique_buyers_k1k2 = len(buyers_k1k2)

    # ── Dev sell (creator selling in scan window before KOL2) ────────────────
    creator_lower = (row.get("creator") or "").lower()
    dev_sell_bnb  = 0.0
    for blk, kind, ev in all_events:
        if kind == "sell" and ev["participant"] == creator_lower and blk <= kol2_block:
            dev_sell_bnb += ev["bnb"]
    # Note: dev sells before kol1_block - 5 are not captured (acceptable tradeoff for speed)
    dev_sell_usd = dev_sell_bnb * bnb_usd

    # ── Post-signal price path (30 min) ───────────────────────────────────────
    post_events = [(b, k, e) for b, k, e in all_events if b >= kol2_block]

    def mcap_near(target_block: int) -> float:
        """Closest bc_mcap to target_block from post-signal events."""
        if not post_events:
            return signal_mcap
        # Pick the last event at or before target; if none, pick first available
        candidate = None
        for blk, _, ev in post_events:
            if blk <= target_block:
                candidate = ev["funds"]
            else:
                break
        if candidate is None:
            candidate = post_events[0][2]["funds"]
        return bc_mcap(candidate, bnb_usd)

    mcap_2m_post  = mcap_near(kol2_block + 40)
    mcap_5m_post  = mcap_near(kol2_block + 100)
    mcap_10m_post = mcap_near(kol2_block + 200)
    mcap_30m_post = mcap_near(kol2_block + 600)

    post_30m = [(b, k, e) for b, k, e in post_events if b <= kol2_block + 600]
    if post_30m:
        all_mcaps_30m = [bc_mcap(e["funds"], bnb_usd) for _, _, e in post_30m]
        min_mcap_30m  = min(all_mcaps_30m)
        max_mcap_30m  = max(all_mcaps_30m)
    else:
        min_mcap_30m = max_mcap_30m = signal_mcap

    price_rebound_pct = (
        (max_mcap_30m - min_mcap_30m) / min_mcap_30m * 100
        if min_mcap_30m > 0 else 0.0
    )

    # 5 min post-signal activity
    post_5m = [(b, k, e) for b, k, e in post_events if b <= kol2_block + 100]
    buy_count_5m_post  = sum(1 for _, k, _ in post_5m if k == "buy")
    sell_count_5m_post = sum(1 for _, k, _ in post_5m if k == "sell")
    net_bnb_5m_post    = sum(
        e["bnb"] if k == "buy" else -e["bnb"]
        for _, k, e in post_5m
    )

    return {
        **row,
        "bnb_price_usd":            round(bnb_usd, 2),
        "entry_mcap_usd":           round(entry_mcap, 2),
        "signal_entry_mcap_usd":    round(signal_mcap, 2),
        "kol1_buy_usd":             round(kol1_buy_usd, 2),
        "kol2_buy_usd":             round(kol2_buy_usd, 2),
        "combined_notional_k1k2_usd": round(kol1_buy_usd + kol2_buy_usd, 2),
        "price_ratio_k2_k1":        round(price_ratio, 4),
        "bonding_curve_pct":        round(bonding_curve_pct, 4),
        "dev_sell_usd":             round(dev_sell_usd, 2),
        # micro-structure
        "buy_count_k1k2":           buy_count_k1k2,
        "sell_count_k1k2":          sell_count_k1k2,
        "unique_buyers_k1k2":       unique_buyers_k1k2,
        "net_bnb_k1k2":             round(net_bnb_k1k2, 4),
        # post-signal
        "mcap_2m_post":             round(mcap_2m_post, 2),
        "mcap_5m_post":             round(mcap_5m_post, 2),
        "mcap_10m_post":            round(mcap_10m_post, 2),
        "mcap_30m_post":            round(mcap_30m_post, 2),
        "min_mcap_30m":             round(min_mcap_30m, 2),
        "max_mcap_30m":             round(max_mcap_30m, 2),
        "price_rebound_pct":        round(price_rebound_pct, 2),
        "buy_count_5m_post":        buy_count_5m_post,
        "sell_count_5m_post":       sell_count_5m_post,
        "net_bnb_5m_post":          round(net_bnb_5m_post, 4),
    }


def _zero_enrichment() -> dict:
    return {
        "kol1_buy_usd": 0.0, "kol2_buy_usd": 0.0, "combined_notional_k1k2_usd": 0.0,
        "price_ratio_k2_k1": 0.0, "bonding_curve_pct": 0.0, "dev_sell_usd": 0.0,
        "buy_count_k1k2": 0, "sell_count_k1k2": 0, "unique_buyers_k1k2": 0, "net_bnb_k1k2": 0.0,
        "mcap_2m_post": 0.0, "mcap_5m_post": 0.0, "mcap_10m_post": 0.0, "mcap_30m_post": 0.0,
        "min_mcap_30m": 0.0, "max_mcap_30m": 0.0, "price_rebound_pct": 0.0,
        "buy_count_5m_post": 0, "sell_count_5m_post": 0, "net_bnb_5m_post": 0.0,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    in_path  = RAW / "signals_raw.jsonl"
    out_path = RAW / "signals_enriched.jsonl"

    if not in_path.exists():
        print(f"ERROR: {in_path} not found. Run 02_build_signals.py first.")
        sys.exit(1)

    # Get current block
    try:
        top_block = int(rpc("eth_blockNumber", []), 16)
        print(f"Current BSC block: {top_block:,}")
    except Exception as e:
        print(f"WARNING: can't get current block: {e}")
        top_block = 90_300_000

    # Load existing output for resume
    existing: set[str] = set()
    if out_path.exists() and not args.force:
        with open(out_path) as f:
            for line in f:
                s = line.strip()
                if s:
                    existing.add(json.loads(s)["token_address"])
        print(f"Resuming: {len(existing)} already enriched")

    # Load input
    rows: list[dict] = []
    with open(in_path) as f:
        for line in f:
            s = line.strip()
            if s:
                rows.append(json.loads(s))
    print(f"Input signals: {len(rows)}")
    todo = [r for r in rows if r["token_address"] not in existing]
    print(f"To enrich: {len(todo)}")

    ok = err = 0
    with open(out_path, "a") as out_f:
        for i, row in enumerate(todo):
            addr = row["token_address"]
            try:
                enriched = enrich_signal(row, top_block)
                out_f.write(json.dumps(enriched, ensure_ascii=False) + "\n")
                out_f.flush()
                ok += 1
                if ok % 25 == 0 or i < 3:
                    sig_mcap = enriched.get("signal_entry_mcap_usd", 0)
                    nbk = enriched.get("net_bnb_k1k2", 0)
                    print(f"  [{ok+err:>4}/{len(todo)}] {addr[:12]}  sig_mcap={sig_mcap:>8,.0f}  net_bnb_k1k2={nbk:+.2f}")
            except Exception as e:
                print(f"  ERROR {addr}: {e}")
                err += 1
                # Write row with zeros rather than skip — no nulls policy
                fallback = {**row, "bnb_price_usd": 600.0,
                            "entry_mcap_usd": 0.0, "signal_entry_mcap_usd": 0.0,
                            **_zero_enrichment()}
                out_f.write(json.dumps(fallback, ensure_ascii=False) + "\n")
                out_f.flush()

    print(f"\n=== DONE === ok={ok} err={err}")
    print(f"→ {out_path}")


if __name__ == "__main__":
    main()
