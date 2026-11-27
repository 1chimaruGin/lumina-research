"""sample_block_timestamps.py — sample block timestamps every N blocks
and store. Used to convert block_number → UTC time accurately for
hour-of-day analysis.

Sampling at 1000 blocks gives ~7.5min resolution which is plenty for
hourly bucketing.
"""
import argparse, concurrent.futures, json, os, sys, time, urllib.request
from itertools import count
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from db import get_client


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


def fetch_block_ts(url, blk):
    for attempt in range(3):
        try:
            res = call(url, "eth_getBlockByNumber", [hex(blk), False], timeout=15)
            r = res.get("result")
            if r and "timestamp" in r:
                return (blk, int(r["timestamp"], 16))
        except Exception:
            time.sleep(1 + attempt)
    return (blk, 0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from-block", type=int, default=45000000)
    ap.add_argument("--to-block", type=int, required=True)
    ap.add_argument("--step", type=int, default=1000, help="Sample every N blocks")
    ap.add_argument("--max-workers", type=int, default=8)
    args = ap.parse_args()

    env = load_env()
    urls = [env["QUICKNODE_BSC_RPC_URL"]]
    if env.get("QUICKNODE_BSC_RPC_URL_2"): urls.append(env["QUICKNODE_BSC_RPC_URL_2"])
    client = get_client()

    client.command("""
        CREATE TABLE IF NOT EXISTS lumina.block_ts (
            block UInt64,
            ts    UInt64,
            ingested_at DateTime DEFAULT now()
        ) ENGINE = ReplacingMergeTree(ingested_at) ORDER BY block
    """)

    blocks = list(range(args.from_block, args.to_block + 1, args.step))
    print(f"Sampling {len(blocks):,} block timestamps every {args.step} blocks")

    n_url = 0; buf = []
    t0 = time.time()
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.max_workers) as pool:
        futs = {}
        for b in blocks:
            url = urls[n_url % len(urls)]; n_url += 1
            futs[pool.submit(fetch_block_ts, url, b)] = b
        n_done = 0
        for fut in concurrent.futures.as_completed(futs):
            try:
                b, ts = fut.result()
                if ts > 0:
                    buf.append((b, ts))
            except Exception:
                pass
            n_done += 1
            if len(buf) >= 5000:
                client.insert("block_ts", buf, column_names=["block","ts"])
                buf = []
            if n_done % 500 == 0:
                el = time.time() - t0; rate = n_done / el
                eta = (len(blocks) - n_done) / max(rate, 0.01)
                print(f"  done={n_done}/{len(blocks)}  rate={rate:.0f}/s  eta={eta/60:.1f}min")
    if buf:
        client.insert("block_ts", buf, column_names=["block","ts"])
    el = time.time() - t0
    print(f"\n=== complete: {el/60:.1f}min, {n_done} samples ===")


if __name__ == "__main__":
    main()
