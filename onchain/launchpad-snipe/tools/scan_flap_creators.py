"""scan_flap_creators.py — Flap.sh TokenCreated event scanner.
Topic: 0x504e7f360b2e5fe33cbaaae4c593bc55305328341bf79009e43e0e3b7f699603
Event: TokenCreated(uint256 ts, address creator, uint256 nonce, address token, ...)
"""
import argparse, concurrent.futures, json, os, sys, time, urllib.request
from itertools import count
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from db import get_client

FLAP = "0xe2cE6ab80874Fa9Fa2aAE65D277Dd6B8e65C9De0"
TOPIC_CREATED = "0x504e7f360b2e5fe33cbaaae4c593bc55305328341bf79009e43e0e3b7f699603"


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
                "address": FLAP, "topics": [TOPIC_CREATED],
                "fromBlock": hex(fb), "toBlock": hex(tb),
            }])
            if "error" in res: raise RuntimeError(str(res["error"]))
            return res.get("result", [])
        except Exception:
            time.sleep(1 + attempt)
    raise RuntimeError(f"failed [{fb}-{tb}]")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from-block", type=int, default=70000000)
    ap.add_argument("--to-block", type=int, required=True)
    ap.add_argument("--max-workers", type=int, default=4)
    ap.add_argument("--chunk", type=int, default=2000)
    args = ap.parse_args()

    env = load_env()
    urls = [env["QUICKNODE_BSC_RPC_URL"]]
    if env.get("QUICKNODE_BSC_RPC_URL_2"): urls.append(env["QUICKNODE_BSC_RPC_URL_2"])

    client = get_client()
    client.command("""
        CREATE TABLE IF NOT EXISTS lumina.flap_creators (
            token_addr   String,
            creator      String,
            nonce        UInt64,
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
    print(f"Flap TokenCreated: {args.from_block:,}→{args.to_block:,} ({len(chunks):,} chunks)", flush=True)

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
                    print(f"  [error] {lo}-{hi}: {e}"); continue
                for lg in logs:
                    data = lg.get("data","").removeprefix("0x")
                    if len(data) < 256: continue
                    # word 0=ts, 1=creator, 2=nonce, 3=token
                    creator = "0x" + data[64:128][24:].lower()
                    nonce = int(data[128:192], 16)
                    token = "0x" + data[192:256][24:].lower()
                    blk = int(lg["blockNumber"], 16)
                    txh = lg.get("transactionHash", "")
                    buf.append((token, creator, nonce, blk, txh))
                    n_created += 1
                n_done += 1
                if len(buf) >= 2000:
                    client.insert("flap_creators", buf,
                        column_names=["token_addr","creator","nonce","create_block","tx_hash"])
                    buf = []
                if n_done % 200 == 0:
                    el = time.time() - t0; rate = n_done/el
                    eta = (len(chunks)-n_done)/max(rate,0.01)
                    print(f"  [{100*n_done/len(chunks):5.1f}%] {n_done}/{len(chunks)}  created={n_created}  rate={rate:.1f}/s  eta={eta/60:.1f}min", flush=True)
    if buf:
        client.insert("flap_creators", buf, column_names=["token_addr","creator","nonce","create_block","tx_hash"])
    print(f"\n=== Flap creators: {(time.time()-t0)/60:.1f}min, {n_created:,} events ===")


if __name__ == "__main__":
    main()
