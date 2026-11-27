"""
check_kol_eth_activity.py — Phase 1 KOL verification.

Read-only. For each priority KOL wallet, fetch recent ETH txs and report:
  - Total tx count (last 30d)
  - Uniswap V2/V3 swap count
  - Mean/median ETH per swap
  - First/last seen tx block

Output: data/kol_eth_activity.csv

Usage:
  python3 tools/check_kol_eth_activity.py

Required env: QUICKNODE_ETH_RPC_URL (or ETHERSCAN_API_KEY for richer data).
"""
import json
import os
import sys
import time
import urllib.request
from itertools import count
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KOL_FILE = ROOT / "kol_wallets" / "eth_kols.json"
OUT_FILE = ROOT / "data" / "kol_eth_activity.csv"

# Uniswap router/factory addresses (mainnet)
UNI_V2_ROUTER  = "0x7a250d5630b4cf539739df2c5dacb4c659f2488d"
UNI_V2_ROUTER2 = "0x68b3465833fb72a70ecdf485e0e4c7bd8665fc45"  # Universal Router v2
UNI_V3_ROUTER  = "0xe592427a0aece92de3edee1f18e0157c05861564"
UNI_UNIVERSAL  = "0x66a9893cc07d91d95644aedd05d03f95e1dba8af"  # Universal v4
WETH           = "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2"

ROUTERS = {UNI_V2_ROUTER, UNI_V2_ROUTER2, UNI_V3_ROUTER, UNI_UNIVERSAL}


_id = count(1)


def load_env() -> dict:
    env = {}
    env_path = ROOT / ".env"
    if not env_path.exists():
        print(f"WARNING: {env_path} not found. Copy .env.example to .env and fill in.")
        return env
    with open(env_path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            env[k] = v
    return env


def rpc_call(url: str, method: str, params: list, timeout: int = 30):
    body = json.dumps({"jsonrpc": "2.0", "id": next(_id), "method": method, "params": params}).encode()
    req = urllib.request.Request(url, data=body, headers={
        "Content-Type": "application/json",
        "User-Agent": "lumina-eth-research/0.1",
        "Accept": "application/json",
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def get_block_number(url: str) -> int:
    res = rpc_call(url, "eth_blockNumber", [])
    return int(res["result"], 16)


def get_eth_balance(url: str, addr: str) -> float:
    res = rpc_call(url, "eth_getBalance", [addr, "latest"])
    if "result" not in res:
        return 0.0
    return int(res["result"], 16) / 1e18


def main():
    env = load_env()
    rpc_url = env.get("QUICKNODE_ETH_RPC_URL", "")
    if not rpc_url:
        print("ERROR: QUICKNODE_ETH_RPC_URL not set in .env")
        print("       Copy .env.example to .env and add your QuickNode ETH endpoint.")
        sys.exit(1)

    with open(KOL_FILE) as f:
        kols = json.load(f)
    priority = kols["priority"]
    print(f"Loaded {len(priority)} priority KOL wallets:")
    for name, addr in priority.items():
        print(f"  {name}: {addr}")

    print()
    cur_block = get_block_number(rpc_url)
    print(f"Current ETH block: {cur_block:,}")
    print()

    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    out_rows = ["name,address,eth_balance,note"]

    for name, addr in priority.items():
        try:
            bal = get_eth_balance(rpc_url, addr)
            note = "active_holder" if bal > 0.01 else "low_or_zero_balance"
            print(f"  {name} ({addr[:10]}...): {bal:.4f} ETH  [{note}]")
            out_rows.append(f"{name},{addr},{bal:.6f},{note}")
        except Exception as e:
            print(f"  {name}: ERROR — {e}")
            out_rows.append(f"{name},{addr},,error:{e}")

    OUT_FILE.write_text("\n".join(out_rows) + "\n")
    print()
    print(f"Wrote {OUT_FILE}")
    print()
    print("Next: enrich with tx count + Uniswap swap analysis.")
    print("      Etherscan API gives this cheaply; or use eth_getLogs over recent blocks.")
    print("      See docs/SCOPE.md for Phase 1 plan.")


if __name__ == "__main__":
    main()
