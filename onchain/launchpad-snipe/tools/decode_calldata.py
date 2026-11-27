#!/usr/bin/env python3
"""
decode_calldata.py — decode a KOL swap() tx to extract the calldata template
for CalldataBuilder.

Usage:
    python3 tools/decode_calldata.py <tx_hash>
    python3 tools/decode_calldata.py <tx_hash> --rpc https://...

Reads QUICKNODE_RPC_URL from .env if --rpc not specified.
Prints each 32-byte ABI word with index, identifies token and WBNB slots.
"""

import sys
import os
import json
import urllib.request
import urllib.error

SWAP_SELECTOR = "4d819a2a"
WBNB = "bb4cdb9cbd36b01bd1cbaebf2de08d9173bc095c"


def load_env(path=".env"):
    env = {}
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if "=" in line:
                    k, v = line.split("=", 1)
                    env[k.strip()] = v.strip()
    except FileNotFoundError:
        pass
    return env


def rpc_call(rpc_url, method, params):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    req = urllib.request.Request(rpc_url, data=body,
                                  headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read())


def decode(tx_hash, rpc_url):
    print(f"\nFetching tx {tx_hash[:18]}...")
    resp = rpc_call(rpc_url, "eth_getTransactionByHash", [tx_hash])
    tx = resp.get("result")
    if not tx:
        print("ERROR: tx not found")
        sys.exit(1)

    print(f"From:      {tx.get('from')}")
    print(f"To:        {tx.get('to')}")
    print(f"Value:     {int(tx.get('value','0x0'), 16) / 1e18:.6f} BNB")
    print(f"GasPrice:  {int(tx.get('gasPrice','0x0'), 16) / 1e9:.1f} gwei")

    inp = tx.get("input", "")
    if not inp.startswith("0x"):
        print("ERROR: no input data")
        sys.exit(1)

    selector = inp[2:10].lower()
    if selector != SWAP_SELECTOR:
        print(f"WARNING: selector is {selector}, expected {SWAP_SELECTOR}")

    data = inp[10:]  # strip selector
    words = [data[i:i+64].lower() for i in range(0, len(data), 64)]

    print(f"\nSelector:  0x{selector}")
    print(f"Words:     {len(words)}\n")

    token_idx = -1
    wbnb_idx  = -1

    for i, w in enumerate(words):
        addr = w[24:]  # lower 20 bytes = last 40 chars
        tag = ""
        if addr == WBNB:
            tag = "  ← WBNB"
            wbnb_idx = i
        # Check non-zero address (potential token)
        elif addr != "0" * 40 and all(c == addr[0] for c in addr) is False:
            # Heuristic: if it looks like an address (non-zero, 40 hex chars)
            if w[:24] == "0" * 24:
                tag = "  ← possible address"
                if token_idx == -1 and addr != WBNB:
                    token_idx = i
                    tag = "  ← TOKEN ADDRESS (word[{}])".format(i)

        print(f"  word[{i:2d}]  0x{w}  {tag}")

    print()
    if token_idx >= 0:
        print(f"TOKEN slot:  word[{token_idx}]  →  addr = 0x{words[token_idx][24:]}")
    if wbnb_idx >= 0:
        print(f"WBNB slot:   word[{wbnb_idx}]  →  {WBNB}")

    print()
    print("─── CalldataBuilder template ────────────────────────────────────")
    print(f"  selector:         0x{selector}")
    print(f"  token_word_index: {token_idx}")
    print(f"  fixed words:      {len(words)} total, replace word[{token_idx}] with token addr")
    print()
    print("  Add to calldata_builder.cpp:")
    print(f'  static const int TOKEN_WORD_INDEX = {token_idx};')
    print(f'  // Full template (replace word[{token_idx}] at runtime):')
    template = SWAP_SELECTOR + "".join(words)
    print(f'  static const std::string CALLDATA_TEMPLATE = "0x{template}";')


def main():
    if len(sys.argv) < 2:
        print("Usage: python3 decode_calldata.py <tx_hash> [--rpc <url>]")
        sys.exit(1)

    tx_hash = sys.argv[1]

    rpc_url = None
    if "--rpc" in sys.argv:
        rpc_url = sys.argv[sys.argv.index("--rpc") + 1]

    if not rpc_url:
        # Try loading from .env (CWD or parent)
        for path in [".env", "../.env", "launchpad-snipe/.env"]:
            env = load_env(path)
            if "QUICKNODE_RPC_URL" in env:
                rpc_url = env["QUICKNODE_RPC_URL"]
                print(f"[env] Using QUICKNODE_RPC_URL from {path}")
                break

    if not rpc_url:
        print("ERROR: No RPC URL. Use --rpc or set QUICKNODE_RPC_URL in .env")
        sys.exit(1)

    decode(tx_hash, rpc_url)


if __name__ == "__main__":
    main()
