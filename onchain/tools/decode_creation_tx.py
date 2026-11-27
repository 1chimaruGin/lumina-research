#!/usr/bin/env python3
"""
decode_creation_tx.py - Full decode of creation transaction for both tokens.

Dump ALL logs from the creation tx and hunt for the initial mcap parameter.
Also check if there's a BNB-pair factory event similar to the USD1 one.
"""

import os
import json, urllib.request

RPC_URL = os.environ.get("QUICKNODE_BSC_RPC_URL", "https://bsc-dataseed.bnbchain.org")

TOKENS = [
    {
        "addr": "0xcd35adece8f084d2f23646c6afed89d6e59f4444",
        "creation_tx": "0x4afd9fb34c8a7f40f7020ad9d05094fec804964a3fedafd7a6509fe850218b54",
        "gmgn_initial": 8.784, "gmgn_grad": 90.0, "quote": "BNB",
        "max_funds_bnb": 18.0,
    },
    {
        "addr": "0xab12ff158d8d3ea748675fa4a5a481a801ff4444",
        "creation_tx": "0xfb0e19d3c95c8ffd13ada622cd2ed956f40e3aa0b37cbba06821255b7b7659d2",
        "gmgn_initial": 7.145, "gmgn_grad": 95.34, "quote": "USD1",
        "max_funds_usd1": 12000.0,
    },
]

BNB_PRICE = 731.4  # approximate at these blocks

def rpc(method, params):
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    req = urllib.request.Request(RPC_URL, data=payload, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())

def get_tx_receipt(tx_hash):
    r = rpc("eth_getTransactionReceipt", [tx_hash])
    return r.get("result") or {}

def analyze_tx(tok):
    tx_hash = tok["creation_tx"]
    print(f"\n{'='*72}")
    print(f"TOKEN: {tok['addr']}")
    print(f"GMGN: initial={tok['gmgn_initial']} BNB, grad={tok['gmgn_grad']} BNB, quote={tok['quote']}")
    print(f"TX: {tx_hash}")
    print(f"{'='*72}")

    receipt = get_tx_receipt(tx_hash)
    logs = receipt.get("logs", [])
    print(f"Total logs in creation tx: {len(logs)}")

    initial_bnb = tok["gmgn_initial"]
    grad_bnb    = tok["gmgn_grad"]

    for i, lg in enumerate(logs):
        contract = lg.get("address", "")
        topics = lg.get("topics", [])
        data = lg.get("data", "0x").removeprefix("0x")
        n_words = len(data) // 64

        print(f"\n  Log[{i}] contract={contract}")
        print(f"    topic[0]: {topics[0] if topics else 'none'}")
        for j, t in enumerate(topics[1:], 1):
            t_int = int(t, 16)
            t_bnb = t_int / 1e18
            t_1e9 = t_int / 1e9
            note = ""
            if abs(t_1e9 - initial_bnb) < 0.2: note = f"  ← /1e9 matches initial!"
            if abs(t_1e9 - grad_bnb) < 1.0:    note = f"  ← /1e9 matches grad!"
            if abs(t_1e9/BNB_PRICE - initial_bnb) < 0.2: note = f"  ← /1e9/BNB matches initial!"
            if abs(t_int - initial_bnb) < 0.5:  note = f"  ← raw matches initial!"
            if abs(t_int - grad_bnb) < 2.0:     note = f"  ← raw matches grad!"
            print(f"    topic[{j}]: {t}  (int={t_int}, /1e18={t_bnb:.4f}, /1e9={t_1e9:.4f}){note}")

        for w in range(n_words):
            word_hex = data[w*64:(w+1)*64]
            iv = int(word_hex, 16)
            as_bnb  = iv / 1e18
            as_1e9  = iv / 1e9
            as_1e9_over_bnb = as_1e9 / BNB_PRICE
            note = ""
            if abs(as_1e9 - initial_bnb) < 0.2:
                note = f"  *** /1e9 MATCHES initial={initial_bnb} BNB ***"
            elif abs(as_bnb - initial_bnb) < 0.2:
                note = f"  *** /1e18 MATCHES initial={initial_bnb} BNB ***"
            elif abs(as_1e9 - grad_bnb) < 1.0:
                note = f"  *** /1e9 MATCHES grad={grad_bnb} BNB ***"
            elif abs(as_bnb - grad_bnb) < 1.0:
                note = f"  *** /1e18 MATCHES grad={grad_bnb} BNB ***"
            elif abs(as_1e9_over_bnb - initial_bnb) < 0.2:
                note = f"  *** /1e9/BNB MATCHES initial={initial_bnb} BNB ***"
            elif abs(iv - initial_bnb) < 0.2:
                note = f"  *** raw MATCHES initial={initial_bnb} BNB ***"
            elif abs(iv - grad_bnb) < 1.0:
                note = f"  *** raw MATCHES grad={grad_bnb} BNB ***"
            # Also show if it could be related to maxFunds
            max_funds = tok.get("max_funds_bnb", tok.get("max_funds_usd1", 0))
            if abs(as_bnb - max_funds) < 0.01 or abs(as_1e9 - max_funds) < 0.01:
                note = f"  ← maxFunds={max_funds}"

            # Decode as address
            as_addr = "0x" + word_hex[24:] if len(word_hex) == 64 else "?"

            print(f"    word[{w:2d}]: {iv:>40}  /1e18={as_bnb:.4f}  /1e9={as_1e9:.4f}  addr={as_addr[:18]}{note}")

    # Summary: check if any specific factory contracts appeared
    factories_seen = set(lg.get("address","") for lg in logs)
    print(f"\n  Contracts in this tx:")
    for c in sorted(factories_seen):
        count = sum(1 for lg in logs if lg.get("address","") == c)
        print(f"    {c}  ({count} log{'s' if count>1 else ''})")

def main():
    for tok in TOKENS:
        analyze_tx(tok)
    print("\nDone.")

if __name__ == "__main__":
    main()
