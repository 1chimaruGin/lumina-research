"""
scan_pcs_pairs.py — scan PancakeSwap V2 Factory for PairCreated events
involving WBNB. Maps memecoin token → PCS pair address (the migration target).

Used by the trader/analytics to know:
  - Which tokens GRADUATED (migrated from bonding curve to PCS)
  - The pair address (for post-migration price analysis)
  - Migration timing (block number)

Output: lumina.token_pcs_pair
"""
from __future__ import annotations
import argparse
import concurrent.futures
import json
import os
import sys
import time
import urllib.request
from itertools import count

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from db import get_client


PCS_V2_FACTORY = "0xca143ce32fe78f1f7019d7d551a6402fc5350c73"
PAIR_CREATED   = "0x0d3648bd0f6ba80134a33ba9275ac585d9d315f0ad8355cddefde31afa28d0e9"
WBNB_PADDED    = "0x000000000000000000000000bb4cdb9cbd36b01bd1cbaebf2de08d9173bc095c"

CHUNK = 5000  # PCS PairCreated is sparse, larger chunks are fine
WORKERS = 6


def load_env():
    env = {}
    with open("/home/kyi/LuminaV2/onchain/launchpad-snipe/.env") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line: continue
            k, v = line.split("=", 1); env[k] = v
    return env


_id = count(1)


def rpc_call(url, method, params, timeout=30):
    body = json.dumps({"jsonrpc":"2.0","id":next(_id),"method":method,"params":params}).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type":"application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def fetch_chunk(url, fb, tb, topic1=None):
    """Get PairCreated events with WBNB at specified topic position (None = either)."""
    topics = [PAIR_CREATED]
    if topic1:
        topics.append(topic1)
    for attempt in range(3):
        try:
            res = rpc_call(url, "eth_getLogs", [{
                "address": PCS_V2_FACTORY, "topics": topics,
                "fromBlock": hex(fb), "toBlock": hex(tb),
            }])
            if "error" in res:
                raise RuntimeError(f"getLogs: {res['error']}")
            return res.get("result", [])
        except Exception:
            time.sleep(1 + attempt)
    raise RuntimeError(f"failed [{fb}-{tb}]")


def parse_pair_event(log: dict) -> tuple | None:
    """PairCreated(token0 indexed, token1 indexed, pair, uint).
    topics = [sig, token0, token1]
    data = pair address (32B padded) + uint
    """
    topics = log.get("topics", [])
    if len(topics) < 3: return None
    token0 = "0x" + topics[1][26:].lower()
    token1 = "0x" + topics[2][26:].lower()
    data = log.get("data", "").removeprefix("0x")
    if len(data) < 64: return None
    pair = "0x" + data[24:64].lower()
    block = int(log["blockNumber"], 16)
    # Determine which is the memecoin (not WBNB)
    wbnb = "0xbb4cdb9cbd36b01bd1cbaebf2de08d9173bc095c"
    if token0 == wbnb:
        memecoin = token1
    elif token1 == wbnb:
        memecoin = token0
    else:
        return None  # not a WBNB pair, skip
    return (memecoin, pair, block, log.get("transactionHash", ""))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from-block", type=int, default=45000000)
    ap.add_argument("--to-block", type=int, required=True)
    ap.add_argument("--max-workers", type=int, default=WORKERS)
    ap.add_argument("--chunk", type=int, default=CHUNK)
    args = ap.parse_args()

    env = load_env()
    urls = [env.get("QUICKNODE_BSC_RPC_URL")]
    if env.get("QUICKNODE_BSC_RPC_URL_2"):
        urls.append(env["QUICKNODE_BSC_RPC_URL_2"])

    client = get_client()
    client.command("""
        CREATE TABLE IF NOT EXISTS lumina.token_pcs_pair (
            token_addr  String,
            pair_addr   String,
            pcs_version LowCardinality(String),
            created_block UInt64,
            tx_hash     String,
            ingested_at DateTime DEFAULT now()
        ) ENGINE = ReplacingMergeTree(ingested_at)
        ORDER BY (token_addr)
    """)

    chunks = []
    cur_b = args.from_block
    while cur_b <= args.to_block:
        nxt = min(cur_b + args.chunk - 1, args.to_block)
        chunks.append((cur_b, nxt))
        cur_b = nxt + 1

    print(f"PCS V2 PairCreated scan: {args.from_block:,} → {args.to_block:,} ({len(chunks):,} chunks)")
    n_url = 0
    buf = []
    n_pairs = 0; n_done = 0
    t0 = time.time()

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.max_workers) as pool:
        wave = args.max_workers * 4
        for s in range(0, len(chunks), wave):
            sub = chunks[s:s+wave]
            futs = {}
            for lo, hi in sub:
                # Single call per chunk: get ALL PairCreated, filter to WBNB in Python
                url = urls[n_url % len(urls)]; n_url += 1
                futs[pool.submit(fetch_chunk, url, lo, hi, None)] = (lo, hi)
            for fut in concurrent.futures.as_completed(futs):
                lo, hi = futs[fut]
                try:
                    logs = fut.result()
                except Exception as e:
                    print(f"  [error] chunk {lo}-{hi}: {e}", flush=True); continue
                for lg in logs:
                    p = parse_pair_event(lg)
                    if not p: continue
                    buf.append((p[0], p[1], "v2", p[2], p[3]))
                    n_pairs += 1
                n_done += 1
                if len(buf) >= 5000:
                    client.insert("token_pcs_pair", buf,
                                  column_names=["token_addr","pair_addr","pcs_version","created_block","tx_hash"])
                    buf = []
                if n_done % 200 == 0:
                    elapsed = time.time() - t0
                    rate = n_done / elapsed
                    print(f"  done={n_done}/{len(chunks)}  pairs={n_pairs}  rate={rate:.0f}/s",
                          flush=True)
    if buf:
        client.insert("token_pcs_pair", buf,
                      column_names=["token_addr","pair_addr","pcs_version","created_block","tx_hash"])
    elapsed = time.time() - t0
    print(f"\n=== complete: {elapsed/60:.1f}min, {n_pairs:,} unique WBNB pairs ===")


if __name__ == "__main__":
    main()
