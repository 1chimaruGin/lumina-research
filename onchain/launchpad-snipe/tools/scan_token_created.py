"""
scan_token_created.py — fetch fourmeme TokenCreated events to attribute true
deployer (dev) for every token in lumina.token_buyers.

Topic: 0x396d5e902b675b032348d3d2e9517ee8f0c4a926603fbc075d3d282ff00cad20
Source: PROXY_MANAGER 0x5c952063c7fc8610ffdb798152d69f0b9550762b

Event data layout (1 word, no indexed params per probe):
  word 0 unknown (counter or creator?)
  word 1 = token address (lower 20 bytes)

Output: lumina.token_creators (token_addr -> creator_addr, block, tx_hash)
"""
from __future__ import annotations
import argparse, concurrent.futures, json, os, sys, time, urllib.request
from itertools import count

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from db import get_client

PROXY = "0x5c952063c7fc8610ffdb798152d69f0b9550762b"
TOPIC_CREATED = "0x396d5e902b675b032348d3d2e9517ee8f0c4a926603fbc075d3d282ff00cad20"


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


def fetch_chunk(url, fb, tb):
    for attempt in range(3):
        try:
            res = rpc_call(url, "eth_getLogs", [{
                "address": PROXY, "topics": [TOPIC_CREATED],
                "fromBlock": hex(fb), "toBlock": hex(tb),
            }])
            if "error" in res: raise RuntimeError(str(res["error"]))
            return res.get("result", [])
        except Exception:
            time.sleep(1 + attempt)
    raise RuntimeError(f"failed [{fb}-{tb}]")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from-block", type=int, default=45000000)
    ap.add_argument("--to-block", type=int, required=True)
    ap.add_argument("--max-workers", type=int, default=4)
    ap.add_argument("--chunk", type=int, default=2000)
    args = ap.parse_args()

    env = load_env()
    urls = [env["QUICKNODE_BSC_RPC_URL"]]
    if env.get("QUICKNODE_BSC_RPC_URL_2"):
        urls.append(env["QUICKNODE_BSC_RPC_URL_2"])

    client = get_client()
    client.command("""
        CREATE TABLE IF NOT EXISTS lumina.token_creators (
            token_addr   String,
            creator      String,
            create_block UInt64,
            tx_hash      String,
            ingested_at  DateTime DEFAULT now()
        ) ENGINE = ReplacingMergeTree(ingested_at) ORDER BY token_addr
    """)

    chunks = []
    cur_b = args.from_block
    while cur_b <= args.to_block:
        nxt = min(cur_b + args.chunk - 1, args.to_block)
        chunks.append((cur_b, nxt))
        cur_b = nxt + 1
    print(f"TokenCreated scan: {args.from_block:,} → {args.to_block:,} ({len(chunks):,} chunks)")

    n_url = 0; buf = []
    n_created = 0; n_done = 0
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
                    print(f"  [error] {lo}-{hi}: {e}", flush=True); continue
                for lg in logs:
                    data = lg.get("data", "").removeprefix("0x")
                    if len(data) < 128: continue
                    # word 0 = creator (= tx sender). word 1 = token addr. word 2 = block ts.
                    word0 = data[0:64]
                    word1 = data[64:128]
                    creator = "0x" + word0[24:].lower()
                    token = "0x" + word1[24:].lower()
                    blk = int(lg["blockNumber"], 16)
                    txh = lg.get("transactionHash", "")
                    buf.append((token, creator, blk, txh))
                    n_created += 1
                n_done += 1
                if len(buf) >= 5000:
                    client.insert("token_creators", buf, column_names=[
                        "token_addr","creator","create_block","tx_hash"])
                    buf = []
                if n_done % 200 == 0:
                    elapsed = time.time() - t0; rate = n_done / elapsed
                    eta = (len(chunks) - n_done) / max(rate,0.01)
                    pct = 100*n_done/len(chunks)
                    print(f"  [{pct:5.1f}%] {n_done}/{len(chunks)}  created={n_created}  rate={rate:.1f}/s  eta={eta/60:.1f}min", flush=True)
    if buf:
        client.insert("token_creators", buf, column_names=["token_addr","creator","create_block","tx_hash"])
    elapsed = time.time() - t0
    print(f"\n=== complete: {elapsed/60:.1f}min, {n_created:,} TokenCreated events ===")


if __name__ == "__main__":
    main()
