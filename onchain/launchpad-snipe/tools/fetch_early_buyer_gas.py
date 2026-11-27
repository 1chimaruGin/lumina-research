"""fetch_early_buyer_gas.py — fetch tx gas for early buyers of high-quality tokens.

For each token created by an A_elite or top-200 B_proven dev:
  - Get first 10 BUY events
  - Fetch tx gasPrice for each
  - Save to lumina.early_buyer_gas

Reveals: which tokens have 'serious money' early (high-gas buyers = conviction).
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


def call(url, method, params, timeout=15):
    body = json.dumps({"jsonrpc":"2.0","id":next(_id),"method":method,"params":params}).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type":"application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def fetch_tx_gas(url, txh):
    for attempt in range(3):
        try:
            res = call(url, "eth_getTransactionByHash", [txh])
            r = res.get("result")
            if r and "gasPrice" in r:
                return int(r["gasPrice"], 16) / 1e9
            return 0.0
        except Exception:
            time.sleep(1 + attempt)
    return 0.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-tokens", type=int, default=2000,
                    help="Number of tokens to sample (default 2000 = ~10K tx)")
    ap.add_argument("--top-n-buyers", type=int, default=10)
    ap.add_argument("--max-workers", type=int, default=8)
    args = ap.parse_args()

    env = load_env()
    urls = [env["QUICKNODE_BSC_RPC_URL"]]
    if env.get("QUICKNODE_BSC_RPC_URL_2"): urls.append(env["QUICKNODE_BSC_RPC_URL_2"])

    client = get_client()
    # Allow heavy aggregation
    client.command("SET max_memory_usage = 10000000000")
    client.command("SET max_bytes_before_external_group_by = 1500000000")
    client.command("SET max_bytes_before_external_sort = 1500000000")
    client.command("""
        CREATE TABLE IF NOT EXISTS lumina.early_buyer_gas (
            token_addr String, buyer String,
            buy_rank UInt8, block UInt64, tx_hash String,
            gas_gwei Float32,
            ingested_at DateTime DEFAULT now()
        ) ENGINE = ReplacingMergeTree(ingested_at)
        ORDER BY (token_addr, buy_rank)
    """)

    # Get tx hashes of first 10 buyers per A_elite/B_proven token (limited to top tokens)
    print("Loading early-buyer tx hashes...")
    # Get migrated A_elite/B_proven tokens first (limited to max_tokens)
    target_toks = client.query(f"""
        SELECT ts.token_addr
        FROM lumina.token_summary ts
        INNER JOIN lumina.dev_quality dq ON ts.dev_wallet = dq.dev_wallet
        WHERE ts.launchpad = 'fourmeme' AND ts.migrated = 1
          AND dq.quality_tier IN ('A_elite', 'B_proven')
        LIMIT {args.max_tokens}
    """).result_rows
    tok_set = "','".join(r[0] for r in target_toks)
    print(f"  Target tokens: {len(target_toks):,}")
    if not tok_set:
        print("No tokens"); return

    rows = client.query(f"""
        SELECT token_addr, buyer, toUInt8(buy_rank), block, tx_hash FROM (
            SELECT token_addr, buyer, block, tx_hash,
                   row_number() OVER (PARTITION BY token_addr ORDER BY block, log_index) AS buy_rank
            FROM lumina.token_buyers
            WHERE is_buy = 1 AND token_addr IN ('{tok_set}')
        )
        WHERE buy_rank <= {args.top_n_buyers}
        ORDER BY token_addr, buy_rank
    """).result_rows
    print(f"  Loaded {len(rows):,} tx to fetch")

    n_url = 0; buf = []
    n_done = 0
    t0 = time.time()
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.max_workers) as pool:
        futs = {}
        for tok, buyer, rank, blk, txh in rows:
            url = urls[n_url % len(urls)]; n_url += 1
            futs[pool.submit(fetch_tx_gas, url, txh)] = (tok, buyer, rank, blk, txh)
        for fut in concurrent.futures.as_completed(futs):
            tok, buyer, rank, blk, txh = futs[fut]
            try: gwei = fut.result()
            except Exception: gwei = 0.0
            buf.append((tok, buyer, rank, blk, txh, gwei))
            n_done += 1
            if len(buf) >= 2000:
                client.insert("early_buyer_gas", buf,
                    column_names=["token_addr","buyer","buy_rank","block","tx_hash","gas_gwei"])
                buf = []
            if n_done % 1000 == 0:
                el = time.time() - t0; rate = n_done/el
                eta = (len(rows)-n_done)/max(rate,0.01)
                print(f"  done={n_done}/{len(rows)} rate={rate:.0f}/s eta={eta/60:.1f}min", flush=True)
    if buf:
        client.insert("early_buyer_gas", buf,
            column_names=["token_addr","buyer","buy_rank","block","tx_hash","gas_gwei"])
    print(f"\n=== complete: {(time.time()-t0)/60:.1f}min, {n_done} tx ===")


if __name__ == "__main__":
    main()
