"""scan_pcs_v3.py — PancakeSwap V3 PoolCreated scanner. Captures V3 pools
where one token is WBNB (i.e., memecoins migrated to V3 instead of V2).

V3 Factory: 0x0bfbcf9fa4f9c56b0f40a671ad40e0805a091865
PoolCreated topic: 0x783cca1c0412dd0d695e784568c96da2e9c22ff989357a2e8b1d9b2b4e6b7118
event PoolCreated(address indexed token0, address indexed token1, uint24 indexed fee, int24 tickSpacing, address pool)

Output: appends to lumina.token_pcs_pair (pcs_version='v3').
"""
from __future__ import annotations
import argparse, concurrent.futures, json, os, sys, time, urllib.request
from itertools import count
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from db import get_client

PCS_V3 = "0x0bfbcf9fa4f9c56b0f40a671ad40e0805a091865"
POOL_CREATED_V3 = "0x783cca1c0412dd0d695e784568c96da2e9c22ff989357a2e8b1d9b2b4e6b7118"
WBNB = "0xbb4cdb9cbd36b01bd1cbaebf2de08d9173bc095c"

CHUNK = 10000  # V3 is sparse


def load_env():
    env = {}
    with open("/home/kyi/LuminaV2/onchain/launchpad-snipe/.env") as f:
        for l in f:
            l = l.strip()
            if not l or l.startswith("#") or "=" not in l: continue
            k, v = l.split("=", 1); env[k] = v
    return env


_id = count(1)


def call(url, method, params, timeout=30):
    body = json.dumps({"jsonrpc":"2.0","id":next(_id),"method":method,"params":params}).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type":"application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def fetch_chunk(url, fb, tb):
    for attempt in range(3):
        try:
            res = call(url, "eth_getLogs", [{
                "address": PCS_V3, "topics": [POOL_CREATED_V3],
                "fromBlock": hex(fb), "toBlock": hex(tb),
            }])
            if "error" in res: raise RuntimeError(str(res["error"]))
            return res.get("result", [])
        except Exception:
            time.sleep(1 + attempt)
    raise RuntimeError(f"failed [{fb}-{tb}]")


def parse(log):
    """V3 PoolCreated: indexed (token0, token1, fee), data (tickSpacing, pool).
    topics: [sig, token0, token1, fee_padded]
    data: tickSpacing(32) + pool(32)
    """
    topics = log.get("topics", [])
    if len(topics) < 4: return None
    token0 = "0x" + topics[1][26:].lower()
    token1 = "0x" + topics[2][26:].lower()
    data = log.get("data","").removeprefix("0x")
    if len(data) < 128: return None
    pool = "0x" + data[64:128][24:].lower()
    blk = int(log["blockNumber"], 16)
    if token0 == WBNB:
        memecoin = token1
    elif token1 == WBNB:
        memecoin = token0
    else:
        return None
    return (memecoin, pool, blk, log.get("transactionHash",""))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from-block", type=int, default=45000000)
    ap.add_argument("--to-block", type=int, required=True)
    ap.add_argument("--max-workers", type=int, default=4)
    args = ap.parse_args()

    env = load_env()
    urls = [env["QUICKNODE_BSC_RPC_URL"]]
    if env.get("QUICKNODE_BSC_RPC_URL_2"): urls.append(env["QUICKNODE_BSC_RPC_URL_2"])
    client = get_client()

    chunks = []
    cur = args.from_block
    while cur <= args.to_block:
        nxt = min(cur + CHUNK - 1, args.to_block)
        chunks.append((cur, nxt))
        cur = nxt + 1
    print(f"PCS V3 PoolCreated: {args.from_block:,} → {args.to_block:,} ({len(chunks):,} chunks @ {CHUNK})")

    n_url = 0; buf = []
    n_pools = 0; n_done = 0
    t0 = time.time()
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.max_workers) as pool:
        wave = args.max_workers * 4
        for s in range(0, len(chunks), wave):
            sub = chunks[s:s+wave]
            futs = {}
            for lo, hi in sub:
                url = urls[n_url % len(urls)]; n_url += 1
                futs[pool.submit(fetch_chunk, url, lo, hi)] = (lo, hi)
            for fut in concurrent.futures.as_completed(futs):
                lo, hi = futs[fut]
                try: logs = fut.result()
                except Exception as e:
                    print(f"  [error] {lo}-{hi}: {e}"); continue
                for lg in logs:
                    p = parse(lg)
                    if p: buf.append((p[0], p[1], "v3", p[2], p[3])); n_pools += 1
                n_done += 1
                if len(buf) >= 1000:
                    client.insert("token_pcs_pair", buf,
                        column_names=["token_addr","pair_addr","pcs_version","created_block","tx_hash"])
                    buf = []
                if n_done % 100 == 0:
                    el = time.time() - t0; rate = n_done / el
                    print(f"  done={n_done}/{len(chunks)} pools={n_pools} rate={rate:.0f}/s")
    if buf:
        client.insert("token_pcs_pair", buf,
            column_names=["token_addr","pair_addr","pcs_version","created_block","tx_hash"])
    el = time.time() - t0
    print(f"\n=== complete: {el/60:.1f}min, {n_pools:,} V3 WBNB pools ===")


if __name__ == "__main__":
    main()
