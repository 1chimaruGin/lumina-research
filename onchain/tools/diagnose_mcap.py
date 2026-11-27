#!/usr/bin/env python3
"""
diagnose_mcap.py — Find the correct mcap formula.

For BNB-pair: dump ALL getTokenInfo words at pre-trade and peak blocks.
  Scan for which word contains GMGN-matching value (~8.784e9 or ~10.28e9).

For USD1-pair: get real BNB/USD price at that block from PancakeSwap V2,
  then convert mcap_usd → mcap_bnb correctly.
"""

import os
import json, time, urllib.request

RPC_URL = os.environ.get("QUICKNODE_BSC_RPC_URL", "https://bsc-dataseed.bnbchain.org")

TOKEN_MANAGER_HELPER3 = "0xF251F83e40a78868FcfA3FA4599Dad6494E46034"
PROXY_MANAGER         = "0x5c952063c7fc8610ffdb798152d69f0b9550762b"
SELECTOR_GET_TOKEN_INFO = "0x1f69565f"

# PancakeSwap V2 WBNB/BUSD pair — getReserves selector
WBNB_BUSD_PAIR = "0x58F876857a02D6762E0101bb5C46A8c1ED44Dc16"
GET_RESERVES   = "0x0902f1ac"  # getReserves()

# GMGN ground truth (in BNB)
GMGN = {
    "0xcd35adece8f084d2f23646c6afed89d6e59f4444": {
        "initial": 8.784, "entry": 9.5, "ath": 10.28, "low": 8.36, "grad": 90.0,
        "from_block": 74049206, "to_block": 74049334, "quote": "BNB",
        # peak event block from previous run
        "peak_block": 74049219, "pre_block": 74049205,
    },
    "0xab12ff158d8d3ea748675fa4a5a481a801ff4444": {
        "initial": 7.145, "ath": 10.43, "low": 6.63, "grad": 95.34,
        "from_block": 74054851, "to_block": 74054976, "quote": "USD1",
        "peak_block": 74054858, "pre_block": 74054850,
    },
}


def rpc(method, params):
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    req = urllib.request.Request(RPC_URL, data=payload, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def eth_call_at(to, calldata, block):
    tag = hex(block) if isinstance(block, int) else block
    r = rpc("eth_call", [{"to": to, "data": calldata}, tag])
    if "error" in r:
        raise RuntimeError(f"eth_call@{tag}: {r['error']}")
    return r.get("result", "0x")


def get_block_timestamp(block_num):
    r = rpc("eth_getBlockByNumber", [hex(block_num), False])
    b = r.get("result") or {}
    ts = b.get("timestamp", "0x0")
    return int(ts, 16)


def get_token_info_raw(token_addr, block):
    a = token_addr.lower().removeprefix("0x").zfill(64)
    calldata = SELECTOR_GET_TOKEN_INFO + a
    result_hex = eth_call_at(TOKEN_MANAGER_HELPER3, calldata, block)
    raw = result_hex.removeprefix("0x")
    return raw


def get_bnb_usd_price(block):
    """Query PancakeSwap V2 WBNB/BUSD pair at a specific block for real BNB price."""
    result_hex = eth_call_at(WBNB_BUSD_PAIR, GET_RESERVES, block)
    raw = result_hex.removeprefix("0x")
    if len(raw) < 3 * 64:
        return None
    # getReserves() returns: reserve0 (BUSD, 18dec), reserve1 (WBNB, 18dec), blockTimestampLast
    # Pair tokens: token0=BUSD, token1=WBNB (sorted by address)
    # BUSD: 0x55d398326f99059ff775485246999027b3197955 (USDT actually)
    # WBNB: 0xbb4cdb9cbd36b01bd1cbaebf2de08d9173bc095c
    # Check which is which by sorting: BUSD < WBNB? No, need to know order.
    # USDT (token0) = 0x55d..., WBNB (token1) = 0xbb4...
    # 0x55 < 0xbb → token0=USDT, token1=WBNB
    # WBNB/BUSD pair: token0=WBNB (0xbb4C < 0xe9e7), token1=BUSD
    r0 = int(raw[0:64], 16) / 1e18   # WBNB reserve
    r1 = int(raw[64:128], 16) / 1e18  # BUSD reserve
    if r0 == 0:
        return None
    return r1 / r0  # BUSD per WBNB = USD price of BNB


def analyze_bnb_pair(addr, info):
    print(f"\n{'='*72}")
    print(f"BNB-PAIR TOKEN: {addr}")
    print(f"GMGN: initial={info['initial']}, ATH={info['ath']}, grad={info['grad']}")
    print(f"{'='*72}")

    pre_block  = info["pre_block"]
    from_block = info["from_block"]
    peak_block = info["peak_block"]

    ts = get_block_timestamp(from_block)
    print(f"\nBlock {from_block} timestamp: {ts}  (use to cross-check date)")

    for label, blk in [("PRE-TRADE", pre_block), ("FIRST_TRADE", from_block), ("PEAK", peak_block)]:
        print(f"\n--- getTokenInfo at block {blk} ({label}) ---")
        try:
            raw = get_token_info_raw(addr, blk)
            n = len(raw) // 64
            print(f"  {n} words")
            target_initial = info["initial"] * 1e9
            target_ath     = info["ath"] * 1e9
            for i in range(n):
                w = raw[i*64:(i+1)*64]
                iv = int(w, 16)
                # interpret as BNB mcap (divided by 1e9)
                as_bnb_mcap = iv / 1e9
                # interpret as BNB amount (divided by 1e18)
                as_bnb_amount = iv / 1e18
                # check if close to GMGN values
                match = ""
                if label == "PRE-TRADE" and abs(as_bnb_mcap - info["initial"]) < 0.5:
                    match = f"  *** MATCHES initial={info['initial']} BNB ***"
                elif label == "FIRST_TRADE" and abs(as_bnb_mcap - info["initial"]) < 0.5:
                    match = f"  *** near initial={info['initial']} BNB ***"
                elif label == "PEAK" and abs(as_bnb_mcap - info["ath"]) < 0.5:
                    match = f"  *** MATCHES ATH={info['ath']} BNB ***"
                print(f"  word[{i:2d}]: {iv:>25}  /1e9={as_bnb_mcap:12.4f} BNB  /1e18={as_bnb_amount:.6f} BNB{match}")
        except Exception as e:
            print(f"  ERROR: {e}")
        time.sleep(0.3)


def analyze_usd1_pair(addr, info):
    print(f"\n{'='*72}")
    print(f"USD1-PAIR TOKEN: {addr}")
    print(f"GMGN: initial={info['initial']}, ATH={info['ath']}, grad={info['grad']}")
    print(f"{'='*72}")

    pre_block  = info["pre_block"]
    from_block = info["from_block"]
    peak_block = info["peak_block"]

    ts = get_block_timestamp(from_block)
    print(f"\nBlock {from_block} timestamp: {ts}")

    # Get actual BNB price at this block
    print(f"\n[BNB PRICE] Querying PancakeSwap V2 WBNB/USDT at block {from_block}:")
    try:
        bnb_price = get_bnb_usd_price(from_block)
        if bnb_price:
            print(f"  BNB/USD at block {from_block}: ${bnb_price:.2f}")
        else:
            print("  Could not determine BNB price")
            bnb_price = None
    except Exception as e:
        print(f"  ERROR: {e}")
        bnb_price = None

    for label, blk in [("PRE-TRADE", pre_block), ("FIRST_TRADE", from_block), ("PEAK", peak_block)]:
        print(f"\n--- getTokenInfo at block {blk} ({label}) ---")
        try:
            raw = get_token_info_raw(addr, blk)
            n = len(raw) // 64
            print(f"  {n} words")
            for i in range(n):
                w = raw[i*64:(i+1)*64]
                iv = int(w, 16)
                as_usd_mcap = iv / 1e9   # USD value if mcap in 1e9 units
                as_bnb_mcap_600 = as_usd_mcap / 600.0
                as_bnb_mcap_real = as_usd_mcap / bnb_price if bnb_price else 0

                match = ""
                if abs(as_bnb_mcap_real - info["initial"]) < 0.3 and label == "PRE-TRADE":
                    match = f"  *** MATCHES initial={info['initial']} BNB ***"
                elif abs(as_bnb_mcap_real - info["ath"]) < 0.3 and label == "PEAK":
                    match = f"  *** MATCHES ATH={info['ath']} BNB ***"

                print(f"  word[{i:2d}]: {iv:>25}  /1e9_usd={as_usd_mcap:10.2f}  @real_bnb={as_bnb_mcap_real:8.4f}  @$600={as_bnb_mcap_600:8.4f}{match}")
        except Exception as e:
            print(f"  ERROR: {e}")
        time.sleep(0.3)


def main():
    for addr, info in GMGN.items():
        if info["quote"] == "BNB":
            analyze_bnb_pair(addr, info)
        else:
            analyze_usd1_pair(addr, info)
        time.sleep(0.5)
    print("\nDone.")


if __name__ == "__main__":
    main()
