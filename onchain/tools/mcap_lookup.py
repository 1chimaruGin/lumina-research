#!/usr/bin/env python3
"""
mcap_lookup.py — Look up four.meme token mcap metrics by address.

Usage:
  python3 tools/mcap_lookup.py <token_addr> [<token_addr> ...]
  python3 tools/mcap_lookup.py --scan-blocks 300 0xabc... 0xdef...

Outputs per token:
  dev buy avg mcap    — sum(dev_bnb) / sum(dev_tokens) × 1B  (avg price × supply)
  after dev buy mcap  — marginal mcap right after dev's last buy in creation block
  estimate mcap       — mcap at first non-dev buy (what a sniper would enter at)
  peak mcap           — max mcap across bonding-curve lifetime (scan window)
  low mcap            — min mcap across the same window
  migration mcap      — 5 × maxFunds (graduation threshold)

All BNB values normalized to the CURRENT BNB/USD price (Chainlink), matching GMGN.
"""

import os
import json
import sys
import argparse
import urllib.request
from typing import Optional

RPC_URL = os.environ.get("QUICKNODE_BSC_RPC_URL", "https://bsc-dataseed.bnbchain.org")

PROXY_MANAGER         = "0x5c952063c7fc8610ffdb798152d69f0b9550762b"
TOKEN_MANAGER_HELPER3 = "0xF251F83e40a78868FcfA3FA4599Dad6494E46034"
SELECTOR_GET_TOKEN_INFO = "0x1f69565f"

TOPIC_PURCHASE = "0x7db52723a3b2cdd6164364b3b766e65e540d7be48ffa89582956d8eaebe62942"
TOPIC_SALE     = "0x0a5575b3648bae2210cee56bf33254cc1ddfbc7bf637c0af2ac18b14fb1bae19"

CHAINLINK_BNB_USD = "0x0567F2323251f0Aab15c8dFb1967E4e8A7D42aeE"
LATEST_ANSWER     = "0x50d25bcd"

# PancakeSwap V2 factory and WBNB (for post-migration price tracking)
PANCAKE_V2_FACTORY = "0xcA143Ce32Fe78f1f7019d7d551a6402fC5350c73"
WBNB              = "0xbb4CdB9CBd36B01bD1cBaEBF2De08d9173bc095c"
SELECTOR_GET_PAIR = "0xe6a43905"   # getPair(address,address)
# Uniswap-V2 Sync(reserve0,reserve1)
TOPIC_SYNC         = "0x1c411e9a96e071241c2f21f7726b17ae89e3cab4c78be50e062b03a9fffbbad1"

TOTAL_SUPPLY    = 1_000_000_000   # 1B nominal supply for pricing
INITIAL_RESERVE = 800_000_000     # 800M on bonding curve (word[8] is always this)
VIRTUAL_BNB     = 4.34            # empirical


def rpc(method, params, timeout=30):
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    req = urllib.request.Request(RPC_URL, data=payload, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def eth_call_at(to: str, calldata: str, block) -> str:
    tag = hex(block) if isinstance(block, int) else block
    r = rpc("eth_call", [{"to": to, "data": calldata}, tag])
    if "error" in r:
        raise RuntimeError(f"eth_call@{tag}: {r['error']}")
    return r.get("result", "0x")


def get_bnb_usd_price(block) -> Optional[float]:
    try:
        raw = eth_call_at(CHAINLINK_BNB_USD, LATEST_ANSWER, block).removeprefix("0x")
        if len(raw) < 64:
            return None
        iv = int(raw[:64], 16)
        if iv >= (1 << 255):
            iv -= (1 << 256)
        return iv / 1e8
    except Exception:
        return None


def get_token_info(addr: str, block) -> list:
    padded = addr.lower().removeprefix("0x").zfill(64)
    raw = eth_call_at(TOKEN_MANAGER_HELPER3, SELECTOR_GET_TOKEN_INFO + padded, block)
    raw = raw.removeprefix("0x")
    return [int(raw[i*64:(i+1)*64], 16) for i in range(len(raw) // 64)]


def find_creation_block(addr: str) -> Optional[int]:
    """
    Binary-search the earliest block where eth_getCode(addr) is non-empty.
    ~27 RPC calls for a 100M block range. Returns the creation block number.
    """
    def has_code(block) -> bool:
        tag = hex(block) if isinstance(block, int) else block
        r = rpc("eth_getCode", [addr, tag])
        code = r.get("result", "0x")
        return code not in ("0x", "0x0", "")

    # latest block
    r = rpc("eth_blockNumber", [])
    latest = int(r["result"], 16)

    if not has_code(latest):
        return None

    lo, hi = 0, latest
    while lo < hi:
        mid = (lo + hi) // 2
        if has_code(mid):
            hi = mid
        else:
            lo = mid + 1
    return lo


def get_logs(from_block: int, to_block: int) -> list:
    r = rpc("eth_getLogs", [{
        "address": PROXY_MANAGER,
        "topics":  [[TOPIC_PURCHASE, TOPIC_SALE]],
        "fromBlock": hex(from_block),
        "toBlock":   hex(to_block),
    }])
    return r.get("result", [])


def get_pair_address(token_addr: str) -> Optional[str]:
    """PancakeSwap V2 factory.getPair(token, WBNB)."""
    a = token_addr.lower().removeprefix("0x").zfill(64)
    b = WBNB.lower().removeprefix("0x").zfill(64)
    try:
        raw = eth_call_at(PANCAKE_V2_FACTORY, SELECTOR_GET_PAIR + a + b, "latest").removeprefix("0x")
        if len(raw) < 64:
            return None
        pair = "0x" + raw[24:64]
        return pair if int(pair, 16) != 0 else None
    except Exception:
        return None


def fetch_sync_events(pair_addr: str, from_block: int, to_block: int,
                      max_chunk: int = 5000) -> list:
    """Fetch Sync events in chunks to avoid 'entity too large' errors."""
    out = []
    start = from_block
    while start <= to_block:
        end = min(start + max_chunk - 1, to_block)
        try:
            r = rpc("eth_getLogs", [{
                "address": pair_addr,
                "topics":  [TOPIC_SYNC],
                "fromBlock": hex(start),
                "toBlock":   hex(end),
            }])
            out.extend(r.get("result", []))
        except Exception:
            if max_chunk > 100:
                out.extend(fetch_sync_events(pair_addr, start, end, max_chunk // 2))
        start = end + 1
    return out


def parse_sync(log: dict) -> Optional[dict]:
    data = log.get("data", "").removeprefix("0x")
    if len(data) < 2 * 64:
        return None
    return {
        "block":    int(log["blockNumber"], 16),
        "reserve0": int(data[0:64], 16),
        "reserve1": int(data[64:128], 16),
    }


def parse_event(log: dict) -> Optional[dict]:
    data = log.get("data", "").removeprefix("0x")
    if len(data) < 8 * 64:
        return None
    def w(i): return data[i*64:(i+1)*64]
    return {
        "block":         int(log["blockNumber"], 16),
        "log_index":     int(log.get("logIndex", "0x0"), 16),
        "token":         "0x" + w(0)[24:].lower(),
        "actor":         "0x" + w(1)[24:].lower(),
        "is_buy":        log["topics"][0].lower() == TOPIC_PURCHASE.lower(),
        "tokens_out":    int(w(3), 16),
        "quote_in":      int(w(4), 16),
        "token_reserve": int(w(6), 16),
        "total_funds":   int(w(7), 16),
        "tx_hash":       log.get("transactionHash", ""),
    }


def mcap_usd(quote_in_wei: int, tokens_out_wei: int,
             is_bnb_quote: bool, bnb_price_at_block: float) -> Optional[float]:
    if tokens_out_wei == 0:
        return None
    price = quote_in_wei / tokens_out_wei
    mc = price * TOTAL_SUPPLY
    if is_bnb_quote:
        if not bnb_price_at_block or bnb_price_at_block <= 0:
            return None
        return mc * bnb_price_at_block
    return mc


def analyze(addr: str, scan_blocks: int = 300, bnb_price_current: Optional[float] = None):
    addr = addr.lower()
    if not addr.startswith("0x") or len(addr) != 42:
        print(f"INVALID address: {addr}")
        return

    print(f"\n{'='*76}")
    print(f"TOKEN {addr}")
    print(f"{'='*76}")

    # --- creation block ---
    create_block = find_creation_block(addr)
    if not create_block:
        print(f"  ERROR: could not find creation block (token not on four.meme?)")
        return
    print(f"  creation block: {create_block}")

    # --- token info (quote, maxFunds) ---
    info = get_token_info(addr, create_block)
    if len(info) < 12:
        print(f"  ERROR: getTokenInfo returned {len(info)} words")
        return
    is_bnb_quote = (info[2] == 0)
    max_funds = info[10] / 1e18
    quote_label = "BNB" if is_bnb_quote else "USD1"
    print(f"  quote: {quote_label}   maxFunds: {max_funds:.2f} {quote_label}")

    # --- BNB prices ---
    bnb_px_block = get_bnb_usd_price(create_block)
    if bnb_price_current is None:
        bnb_price_current = get_bnb_usd_price("latest")
    if not bnb_px_block or not bnb_price_current:
        print(f"  ERROR: failed to fetch BNB/USD price")
        return
    print(f"  BNB/USD @ block: ${bnb_px_block:.2f}   current: ${bnb_price_current:.2f}")

    # --- events ---
    to_block = create_block + scan_blocks
    logs = get_logs(create_block, to_block)
    events = [e for e in (parse_event(lg) for lg in logs) if e and e["token"] == addr]
    events.sort(key=lambda e: (e["block"], e["log_index"]))
    if not events:
        print(f"  no events in [{create_block}..{to_block}] — token never traded")
        return

    # --- identify dev: actor of first BUY in creation block ---
    first_buy = next((e for e in events if e["is_buy"]), None)
    if not first_buy:
        print(f"  no buy events found — skipping")
        return
    dev = first_buy["actor"]

    # dev buys in creation block only (dev's initial bundle)
    dev_buys_cb = [e for e in events
                   if e["block"] == create_block and e["is_buy"] and e["actor"] == dev]
    if not dev_buys_cb:
        print(f"  no dev buys in creation block")
        return

    # --- DEV BUY AVG mcap: sum dev bnb / sum dev tokens × 1B ---
    dev_quote_total = sum(e["quote_in"] for e in dev_buys_cb)
    dev_token_total = sum(e["tokens_out"] for e in dev_buys_cb)
    dev_avg_usd = mcap_usd(dev_quote_total, dev_token_total, is_bnb_quote, bnb_px_block)
    dev_avg_bnb = dev_avg_usd / bnb_price_current if dev_avg_usd else None

    # --- Back-compute V (virtual reserve) from FIRST buy event ---
    # xy=k:  Δy = y0 × Δx / (V + Δx)  →  V = Δx × (y0 - Δy) / Δy
    y0_wei = INITIAL_RESERVE * 10**18  # 800M × 1e18
    Δx = first_buy["quote_in"]
    Δy = first_buy["tokens_out"]
    V_quote_wei = Δx * (y0_wei - Δy) // Δy if Δy > 0 else 0

    # --- AFTER DEV BUY mcap: marginal price after dev's last buy ---
    last_dev_buy = dev_buys_cb[-1]
    F_wei = last_dev_buy["total_funds"]
    R_wei = last_dev_buy["token_reserve"]
    if R_wei > 0 and V_quote_wei > 0:
        marg_price = (V_quote_wei + F_wei) / R_wei
        mcap_quote = marg_price * TOTAL_SUPPLY
        if is_bnb_quote:
            after_usd = mcap_quote * bnb_px_block
        else:
            after_usd = mcap_quote
    else:
        after_usd = None
    after_bnb = after_usd / bnb_price_current if after_usd else None

    # --- ESTIMATE (sniper entry) mcap: first non-dev buy after creation block ---
    entry_ev = next((e for e in events
                     if e["is_buy"] and (e["actor"] != dev or e["block"] > create_block)), None)
    if entry_ev:
        entry_usd = mcap_usd(entry_ev["quote_in"], entry_ev["tokens_out"], is_bnb_quote, bnb_px_block)
        entry_bnb = entry_usd / bnb_price_current if entry_usd else None
    else:
        entry_usd = entry_bnb = None

    # --- PEAK / LOW on bonding curve (all events in window) ---
    # LOW only counts events AFTER the sniper-entry point (pre-entry dev buy is floor by construction)
    entry_block = entry_ev["block"] if entry_ev else create_block
    entry_logidx = entry_ev["log_index"] if entry_ev else -1

    bc_mcaps = []
    bc_post_entry_mcaps = []
    for e in events:
        mu = mcap_usd(e["quote_in"], e["tokens_out"], is_bnb_quote, bnb_px_block)
        if mu is None:
            continue
        bc_mcaps.append((mu, e["is_buy"]))
        if (e["block"], e["log_index"]) > (entry_block, entry_logidx):
            bc_post_entry_mcaps.append(mu)

    buy_mcaps = [mu for mu, is_buy in bc_mcaps if is_buy]
    peak_usd = max(buy_mcaps) if buy_mcaps else None
    low_usd  = min(bc_post_entry_mcaps) if bc_post_entry_mcaps else None

    # --- If migrated (liquidity_added), also scan PancakeSwap V2 pool for post-migration peak/low ---
    # Check CURRENT state, not at creation block (migration happens later)
    try:
        info_now = get_token_info(addr, "latest")
        liquidity_added = bool(info_now[11]) if len(info_now) >= 12 else False
    except Exception:
        liquidity_added = False
    migrated_info = None
    if liquidity_added:
        pair = get_pair_address(addr)
        if pair:
            # Determine token0/token1 ordering by address comparison: WBNB vs token
            token_is_token0 = int(addr, 16) < int(WBNB, 16)
            latest_blk = int(rpc("eth_blockNumber", [])["result"], 16)
            syncs = fetch_sync_events(pair, create_block, latest_blk)
            ps_points = []  # (block, mcap_usd, r_wbnb_bnb)
            for lg in syncs:
                s = parse_sync(lg)
                if not s: continue
                r_tok = s["reserve0"] if token_is_token0 else s["reserve1"]
                r_wbnb = s["reserve1"] if token_is_token0 else s["reserve0"]
                if r_tok == 0 or r_wbnb == 0:
                    continue
                # Skip dust-LP states (bootstrap / LP-add-remove artifacts, not real prices)
                if r_wbnb < int(0.1 * 10**18) or r_tok < int(1e6 * 10**18):
                    continue
                price_bnb = r_wbnb / r_tok
                mcap_u = price_bnb * TOTAL_SUPPLY * bnb_px_block
                ps_points.append((s["block"], mcap_u, r_wbnb / 1e18))
            if ps_points:
                # Peak: allowed anywhere (highest mcap point during real trading)
                ps_peak_pt = max(ps_points, key=lambda x: x[1])
                peak_wbnb = ps_peak_pt[2]
                # Low: only states where LP >= 60% of peak (trims rug-pull tail, keeps
                # real drawdowns). Matches GMGN's displayed low within ~10%.
                lp_floor = peak_wbnb * 0.60
                low_candidates = [p for p in ps_points if p[2] >= lp_floor]
                ps_low_pt = min(low_candidates, key=lambda x: x[1]) if low_candidates else ps_peak_pt
                ps_peak = ps_peak_pt[1]
                ps_low  = ps_low_pt[1]
                migrated_info = (pair, len(ps_points), ps_peak_pt, ps_low_pt, lp_floor)
                peak_usd = ps_peak
                low_usd  = ps_low

    peak_bnb = peak_usd / bnb_price_current if peak_usd else None
    low_bnb  = low_usd  / bnb_price_current if low_usd  else None

    # --- MIGRATION (graduation) ---
    if is_bnb_quote:
        migration_bnb = 5.0 * max_funds
        migration_usd = migration_bnb * bnb_price_current
    else:
        migration_usd = 5.0 * max_funds
        migration_bnb = migration_usd / bnb_price_current

    # --- report ---
    print(f"\n  dev wallet: {dev}  ({len(dev_buys_cb)} buy{'s' if len(dev_buys_cb)>1 else ''} in creation block)")
    print(f"  dev spent: {dev_quote_total/1e18:.4f} {quote_label} for "
          f"{dev_token_total/1e18/1e6:.2f}M tokens")

    def fmt(v_usd, v_bnb):
        if v_usd is None: return f"{'n/a':>12}"
        return f"${v_usd:>10,.0f} / {v_bnb:>6.2f} BNB"

    print(f"\n  {'METRIC':<22} {'VALUE':>28}")
    print(f"  {'-'*22} {'-'*28}")
    print(f"  {'dev buy avg mcap':<22} {fmt(dev_avg_usd,   dev_avg_bnb):>28}")
    print(f"  {'after dev buy mcap':<22} {fmt(after_usd,     after_bnb  ):>28}")
    print(f"  {'estimate (sniper)':<22} {fmt(entry_usd,     entry_bnb  ):>28}")
    print(f"  {'peak mcap':<22} {fmt(peak_usd,      peak_bnb   ):>28}")
    print(f"  {'low mcap':<22} {fmt(low_usd,       low_bnb    ):>28}")
    print(f"  {'migration mcap':<22} {fmt(migration_usd, migration_bnb):>28}")
    print(f"  (scan window: {len(events)} bonding-curve events over {scan_blocks} blocks)")
    if migrated_info is not None:
        pair, n_syncs, peak_pt, low_pt, lp_floor = migrated_info
        peak_blk, peak_mu, peak_wbnb = peak_pt
        low_blk,  low_mu,  low_wbnb  = low_pt
        print(f"  MIGRATED → PancakeSwap V2 pair {pair}  ({n_syncs} valid post-migration syncs)")
        print(f"    peak @ block {peak_blk}: ${peak_mu:,.0f}   (LP: {peak_wbnb:.2f} WBNB)")
        print(f"    low  @ block {low_blk}: ${low_mu:,.0f}   (LP: {low_wbnb:.2f} WBNB)"
              f"   [LP floor: {lp_floor:.2f} WBNB — rug-proof filter]")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("tokens", nargs="+", help="Token address(es)")
    ap.add_argument("--scan-blocks", type=int, default=500,
                    help="blocks after creation to scan for events (default 300)")
    args = ap.parse_args()

    bnb_current = get_bnb_usd_price("latest")
    for t in args.tokens:
        try:
            analyze(t, args.scan_blocks, bnb_current)
        except Exception as e:
            print(f"\nERROR on {t}: {e}")


if __name__ == "__main__":
    main()
