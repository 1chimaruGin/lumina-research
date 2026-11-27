#!/usr/bin/env python3
"""
mcap_correct.py — Correct mcap calculation for four.meme tokens.

Formula (from user, confirmed empirically for USD1 pair):
  avg_price = (quote_in / tokens_out)   # quote = BNB or USD1 (both 18 decimals)
  mcap_bnb  = avg_price × TOTAL_SUPPLY (1B)                if quote = BNB
  mcap_bnb  = avg_price × TOTAL_SUPPLY / bnb_price_at_block if quote = USD1

Metrics reported per token:
  initial  = mcap after dev buy (first TokenPurchase event)
  entry    = same as initial (dev buy is our entry proxy) OR min over first-N events
  peak     = max mcap across all TokenPurchase events on bonding curve
  low      = min mcap across all events in window
  migration = 5 × maxFunds (from getTokenInfo, BNB for BNB-pair / USD1→BNB for USD1)

BNB/USD price fetched at-block from PancakeSwap V2 WBNB/USDT pool (no hardcoded $600).
"""

import os
import json
import time
import sys
import urllib.request
from typing import Optional

RPC_URL = os.environ.get("QUICKNODE_BSC_RPC_URL", "https://bsc-dataseed.bnbchain.org")

PROXY_MANAGER         = "0x5c952063c7fc8610ffdb798152d69f0b9550762b"
TOKEN_MANAGER_HELPER3 = "0xF251F83e40a78868FcfA3FA4599Dad6494E46034"
SELECTOR_GET_TOKEN_INFO = "0x1f69565f"

TOPIC_PURCHASE = "0x7db52723a3b2cdd6164364b3b766e65e540d7be48ffa89582956d8eaebe62942"
TOPIC_SALE     = "0x0a5575b3648bae2210cee56bf33254cc1ddfbc7bf637c0af2ac18b14fb1bae19"

# Chainlink BNB/USD oracle on BSC — authoritative price feed, 8 decimals
CHAINLINK_BNB_USD = "0x0567F2323251f0Aab15c8dFb1967E4e8A7D42aeE"
LATEST_ANSWER     = "0x50d25bcd"  # latestAnswer()

TOTAL_SUPPLY = 1_000_000_000  # 1B — four.meme standard

# Known ground-truth tokens (add more here)
TOKENS = [
    {
        "addr": "0xcd35adece8f084d2f23646c6afed89d6e59f4444",
        "create_block": 74049206,
        "scan_blocks": 150,
        "gmgn": {"initial": 8.784, "entry": 9.5, "ath": 10.28, "low": 8.36, "grad": 90.0},
    },
    {
        "addr": "0xab12ff158d8d3ea748675fa4a5a481a801ff4444",
        "create_block": 74054851,
        "scan_blocks": 150,
        "gmgn": {"initial": 7.145, "ath": 10.43, "low": 6.63, "grad": 95.34},
    },
    {
        "addr": "0x444433ef3de824cd359914f1279ca825c69b2ae1",
        "create_block": 92682385,
        "scan_blocks": 200,
        "gmgn": {"initial": 16.12, "entry": 18.0, "ath": 36.05, "low": 15.57, "grad": 250.0},
    },
    {
        "addr": "0x444445e71eb6dca859d802b887ead4db23c1a1b6",
        "create_block": 92657562,
        "scan_blocks": 200,
        "gmgn": {"initial": 16.62, "entry": 17.27, "ath": 18.7, "grad": 250.0},
    },
    {
        "addr": "0x444441f436fc5ee57eef16b3f454be563490ea76",
        "create_block": 92656527,
        "scan_blocks": 200,
        "gmgn": {},
    },
]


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


def get_bnb_usd_price(block: int) -> Optional[float]:
    """Chainlink BNB/USD oracle → BNB price in USD (8 decimals)."""
    try:
        raw = eth_call_at(CHAINLINK_BNB_USD, LATEST_ANSWER, block).removeprefix("0x")
        if len(raw) < 64:
            return None
        # latestAnswer returns int256; interpret as signed
        iv = int(raw[:64], 16)
        if iv >= (1 << 255):
            iv -= (1 << 256)
        return iv / 1e8
    except Exception as e:
        print(f"    [warn] bnb price fetch failed @{block}: {e}")
        return None


def get_token_info(addr: str, block: int) -> list:
    padded = addr.lower().removeprefix("0x").zfill(64)
    raw = eth_call_at(TOKEN_MANAGER_HELPER3, SELECTOR_GET_TOKEN_INFO + padded, block)
    raw = raw.removeprefix("0x")
    return [int(raw[i*64:(i+1)*64], 16) for i in range(len(raw) // 64)]


def get_logs(from_block: int, to_block: int) -> list:
    r = rpc("eth_getLogs", [{
        "address": PROXY_MANAGER,
        "topics":  [[TOPIC_PURCHASE, TOPIC_SALE]],
        "fromBlock": hex(from_block),
        "toBlock":   hex(to_block),
    }])
    return r.get("result", [])


def parse_event(log: dict) -> Optional[dict]:
    data = log.get("data", "").removeprefix("0x")
    if len(data) < 8 * 64:
        return None
    def w(i): return data[i*64:(i+1)*64]
    return {
        "block":         int(log["blockNumber"], 16),
        "token":         "0x" + w(0)[24:].lower(),
        "is_buy":        log["topics"][0].lower() == TOPIC_PURCHASE.lower(),
        "tokens_out":    int(w(3), 16),      # or tokens_in for sale
        "quote_in":      int(w(4), 16),      # BNB or USD1 wei (18 dec)
        "token_reserve": int(w(6), 16),
        "total_funds":   int(w(7), 16),
        "tx_hash":       log.get("transactionHash", ""),
    }


def compute_mcap_usd(quote_in_wei: int, tokens_out_wei: int,
                     is_bnb_quote: bool, bnb_price_at_block: float) -> Optional[float]:
    """
    Market cap in USD: avg_price × TOTAL_SUPPLY, all converted to USD.
    - BNB-pair: mcap_usd = (bnb_in / tokens_out × 1B) × bnb_price_at_that_block
    - USD1-pair: mcap_usd = usd1_in / tokens_out × 1B (USD1 ≈ 1 USD)
    """
    if tokens_out_wei == 0:
        return None
    price_quote_per_token = quote_in_wei / tokens_out_wei
    mcap_quote = price_quote_per_token * TOTAL_SUPPLY
    if is_bnb_quote:
        if not bnb_price_at_block or bnb_price_at_block <= 0:
            return None
        return mcap_quote * bnb_price_at_block
    return mcap_quote  # USD1 ≈ 1 USD


def analyze(tok: dict):
    addr = tok["addr"].lower()
    create_block = tok["create_block"]
    to_block = create_block + tok.get("scan_blocks", 150)
    gmgn = tok.get("gmgn", {})

    print(f"\n{'='*76}")
    print(f"TOKEN: {addr}")
    print(f"Create block: {create_block}  scan window: [{create_block}..{to_block}]")
    if gmgn:
        parts = [f"{k}={v}" for k, v in gmgn.items()]
        print(f"GMGN ground truth: {', '.join(parts)}")
    print(f"{'='*76}")

    # --- 1. detect quote type via getTokenInfo ---
    info = get_token_info(addr, create_block)
    if len(info) < 12:
        print(f"  ERROR: getTokenInfo returned {len(info)} words (expected 12)")
        return
    is_bnb_quote = (info[2] == 0)
    max_funds_wei = info[10]
    max_funds = max_funds_wei / 1e18
    quote_label = "BNB" if is_bnb_quote else "USD1"
    print(f"  quote = {quote_label}, maxFunds = {max_funds:.4f} {quote_label}")

    # --- 2. fetch BNB prices: at-block (for BNB→USD) and current (for USD→BNB display) ---
    bnb_price_at_block = get_bnb_usd_price(create_block)
    bnb_price_current  = get_bnb_usd_price("latest")
    print(f"  BNB/USD @ create block: ${bnb_price_at_block:.2f}" if bnb_price_at_block
          else "  [warn] no BNB price at block")
    print(f"  BNB/USD @ current:      ${bnb_price_current:.2f}" if bnb_price_current
          else "  [warn] no current BNB price")

    # --- 3. graduation mcap ---
    # BNB-pair: native 5 × maxFunds BNB (fixed bonding-curve parameter, no conversion)
    # USD1-pair: 5 × maxFunds USD, displayed in BNB at current price
    if is_bnb_quote:
        grad_bnb_display = 5.0 * max_funds
        grad_usd = grad_bnb_display * (bnb_price_current or 0)
    else:
        grad_usd = 5.0 * max_funds
        grad_bnb_display = grad_usd / bnb_price_current if bnb_price_current else None
    print(f"  MIGRATION mcap (5×maxFunds): {grad_usd:,.0f} USD / "
          f"{grad_bnb_display:.2f} BNB"
          if grad_bnb_display is not None else f"  MIGRATION: {grad_usd:,.0f} USD")

    # --- 4. fetch trade events ---
    logs = get_logs(create_block, to_block)
    events = [e for e in (parse_event(lg) for lg in logs) if e and e["token"] == addr]
    events.sort(key=lambda e: e["block"])
    print(f"  events in window: {len(events)}")
    if not events:
        print("  no events — skipping")
        return

    # --- 5. compute USD mcap per event, then convert to BNB via current BNB price ---
    # mcap_usd = (quote_in / tokens_out) × 1B (× bnb_price_at_block for BNB-pair)
    # BNB price is effectively constant over the 150-block (~7min) window; reuse create-block price
    per_event = []
    for ev in events:
        mcap_usd = compute_mcap_usd(ev["quote_in"], ev["tokens_out"],
                                    is_bnb_quote, bnb_price_at_block or 0)
        mcap_bnb = (mcap_usd / bnb_price_current
                    if mcap_usd is not None and bnb_price_current else None)
        per_event.append({
            "block": ev["block"],
            "is_buy": ev["is_buy"],
            "mcap_usd": mcap_usd,
            "mcap_bnb": mcap_bnb,
            "quote_in": ev["quote_in"] / 1e18,
            "tokens_out": ev["tokens_out"] / 1e18,
            "total_funds": ev["total_funds"] / 1e18,
            "token_reserve": ev["token_reserve"] / 1e18,
        })

    valid = [p for p in per_event if p["mcap_bnb"] is not None]
    if not valid:
        print("  no valid mcaps — skipping")
        return

    # --- 6. per-event table ---
    print(f"\n  {'blk':>9} {'dir':4} {'q_in':>10} {'totF':>9} "
          f"{'mcap_usd':>10} {'mcap_bnb':>9}")
    for p in per_event[:12]:
        tag = "BUY " if p["is_buy"] else "SELL"
        mu = f"{p['mcap_usd']:,.0f}" if p['mcap_usd'] is not None else "n/a"
        mb = f"{p['mcap_bnb']:.3f}"  if p['mcap_bnb'] is not None else "n/a"
        print(f"  {p['block']:>9} {tag} {p['quote_in']:>10.4f} {p['total_funds']:>9.3f} "
              f"{mu:>10} {mb:>9}")
    if len(per_event) > 12:
        print(f"  ... ({len(per_event) - 12} more)")

    buys = [p for p in valid if p["is_buy"]]
    initial_bnb = valid[0]["mcap_bnb"]
    peak_bnb = max((p["mcap_bnb"] for p in buys), default=initial_bnb)
    low_bnb  = min(p["mcap_bnb"] for p in valid)
    final_bnb = valid[-1]["mcap_bnb"]
    initial_usd = valid[0]["mcap_usd"]
    peak_usd = max((p["mcap_usd"] for p in buys), default=initial_usd)
    low_usd  = min(p["mcap_usd"] for p in valid)

    print(f"\n  === RESULT ({quote_label} quote, BNB prices normalized to current ${bnb_price_current:.2f}) ===")
    print(f"  {'metric':<12} {'USD':>14}  {'BNB':>10}  {'GMGN':>8}")
    print(f"  {'INITIAL':<12} {initial_usd:>14,.0f}  {initial_bnb:>10.3f}  "
          f"{gmgn.get('initial', '—'):>8}")
    print(f"  {'PEAK':<12} {peak_usd:>14,.0f}  {peak_bnb:>10.3f}  "
          f"{gmgn.get('ath', '—'):>8}")
    print(f"  {'LOW':<12} {low_usd:>14,.0f}  {low_bnb:>10.3f}  "
          f"{gmgn.get('low', '—'):>8}")
    print(f"  {'FINAL':<12} {valid[-1]['mcap_usd']:>14,.0f}  {final_bnb:>10.3f}")
    print(f"  {'MIGRATION':<12} {grad_usd:>14,.0f}  "
          f"{grad_bnb_display:>10.2f}  {gmgn.get('grad', '—'):>8}"
          if grad_bnb_display is not None else
          f"  {'MIGRATION':<12} {grad_usd:>14,.0f}")

    if gmgn.get("initial") is not None:
        print(f"\n  diff vs GMGN: initial {(initial_bnb - gmgn['initial'])/gmgn['initial']*100:+.2f}%"
              f"   peak {(peak_bnb - gmgn['ath'])/gmgn['ath']*100:+.2f}%"
              + (f"   low {(low_bnb - gmgn['low'])/gmgn['low']*100:+.2f}%"
                 if gmgn.get('low') else ''))


def main():
    for tok in TOKENS:
        try:
            analyze(tok)
        except Exception as e:
            print(f"  ERROR on {tok['addr']}: {e}")
        time.sleep(0.5)
    print("\nDone.")


if __name__ == "__main__":
    main()
