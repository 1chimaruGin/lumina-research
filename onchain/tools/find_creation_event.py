#!/usr/bin/env python3
"""
find_creation_event.py - Find the four.meme factory creation event for a token.

The factory emits a creation event with bonding curve params (including initial mcap).
GMGN reads this creation event for its "initial" mcap, not the first trade event.
"""

import os
import json, urllib.request

RPC_URL = os.environ.get("QUICKNODE_BSC_RPC_URL", "https://bsc-dataseed.bnbchain.org")

PROXY_MANAGER = "0x5c952063c7fc8610ffdb798152d69f0b9550762b"

# Tokens to investigate
TOKENS = [
    {
        "addr": "0xcd35adece8f084d2f23646c6afed89d6e59f4444",
        "block": 74049206,
        "gmgn_initial": 8.784,
        "gmgn_grad": 90.0,
        "quote": "BNB",
    },
    {
        "addr": "0xab12ff158d8d3ea748675fa4a5a481a801ff4444",
        "block": 74054851,
        "gmgn_initial": 7.145,
        "gmgn_grad": 95.34,
        "quote": "USD1",
    },
]


def rpc(method, params):
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    req = urllib.request.Request(RPC_URL, data=payload, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def get_all_logs_in_block(block_num):
    """Get ALL logs from a block (no address filter)."""
    r = rpc("eth_getLogs", [{
        "fromBlock": hex(block_num),
        "toBlock": hex(block_num),
    }])
    return r.get("result", [])


def get_tx_receipt(tx_hash):
    r = rpc("eth_getTransactionReceipt", [tx_hash])
    return r.get("result") or {}


def get_block_txs(block_num):
    r = rpc("eth_getBlockByNumber", [hex(block_num), True])
    b = r.get("result") or {}
    return b.get("transactions", [])


def analyze_token(tok):
    addr = tok["addr"].lower()
    block = tok["block"]
    print(f"\n{'='*72}")
    print(f"TOKEN: {addr}")
    print(f"GMGN: initial={tok['gmgn_initial']} BNB, grad={tok['gmgn_grad']} BNB")
    print(f"Block: {block}")
    print(f"{'='*72}")

    # Get all logs in the creation block
    print(f"\n[1] ALL logs in block {block}...")
    logs = get_all_logs_in_block(block)
    print(f"    Total logs in block: {len(logs)}")

    # Filter: find logs that mention our token address anywhere
    token_hex = addr.removeprefix("0x")  # 40 hex chars
    relevant_logs = []
    for lg in logs:
        # Check topics and data for token address
        all_hex = "".join(lg.get("topics", [])) + lg.get("data", "")
        if token_hex in all_hex.lower():
            relevant_logs.append(lg)

    print(f"    Logs mentioning token address: {len(relevant_logs)}")

    for i, lg in enumerate(relevant_logs):
        contract = lg.get("address", "")
        topics = lg.get("topics", [])
        data = lg.get("data", "0x").removeprefix("0x")
        tx_hash = lg.get("transactionHash", "")
        log_idx = lg.get("logIndex", "?")

        print(f"\n  Log[{log_idx}] from contract: {contract}")
        print(f"    tx: {tx_hash}")
        print(f"    topic[0]: {topics[0] if topics else 'none'}")
        for j, t in enumerate(topics[1:], 1):
            print(f"    topic[{j}]: {t}")

        n_words = len(data) // 64
        print(f"    data: {n_words} words")
        for w in range(n_words):
            word_hex = data[w*64:(w+1)*64]
            iv = int(word_hex, 16)
            # Try various interpretations
            as_addr = "0x" + word_hex[24:]
            as_bnb  = iv / 1e18
            as_1e9  = iv / 1e9
            note = ""
            if abs(as_1e9 - tok["gmgn_initial"]) < 0.2:
                note = f"  ← MATCHES gmgn_initial={tok['gmgn_initial']}!"
            elif abs(as_bnb - tok["gmgn_initial"]) < 0.2:
                note = f"  ← /1e18 MATCHES gmgn_initial!"
            elif abs(as_1e9 - tok["gmgn_grad"]) < 1.0:
                note = f"  ← MATCHES gmgn_grad={tok['gmgn_grad']}!"
            print(f"    word[{w:2d}]: {iv:>40}  /1e18={as_bnb:.4f}  /1e9={as_1e9:.4f}  addr={as_addr[:18]}{note}")

    # Also find the creation transaction (first tx to involve this token)
    print(f"\n[2] Finding creation transaction...")
    txs = get_block_txs(block)
    print(f"    Transactions in block: {len(txs)}")

    for tx in txs:
        tx_to = (tx.get("to") or "").lower()
        tx_input = tx.get("input", "")
        # Token address might appear in input data
        if token_hex in tx_input.lower() or tx_to == PROXY_MANAGER.lower():
            receipt = get_tx_receipt(tx["hash"])
            for lg in receipt.get("logs", []):
                all_hex = "".join(lg.get("topics", [])) + lg.get("data", "")
                if token_hex in all_hex.lower():
                    print(f"\n  CREATION TX: {tx['hash']}")
                    print(f"    from: {tx.get('from', '')}")
                    print(f"    to:   {tx.get('to', '')}")
                    print(f"    value: {int(tx.get('value','0x0'),16)/1e18:.6f} BNB")
                    break
            break


def main():
    for tok in TOKENS:
        analyze_token(tok)
    print("\nDone.")


if __name__ == "__main__":
    main()
