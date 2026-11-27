"""fetch_kol_tx_gas.py — fetch tx-level gas paid for top KOL trades.

Higher gwei = higher conviction. Stratifies KOL signals by urgency.

Output: lumina.kol_tx_gas (token, kol, block, tx_hash, gas_price_gwei)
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
                return int(r["gasPrice"], 16) / 1e9  # gwei
            return 0.0
        except Exception:
            time.sleep(1 + attempt)
    return 0.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-tx", type=int, default=20000)
    ap.add_argument("--max-workers", type=int, default=8)
    args = ap.parse_args()

    env = load_env()
    urls = [env["QUICKNODE_BSC_RPC_URL"]]
    if env.get("QUICKNODE_BSC_RPC_URL_2"): urls.append(env["QUICKNODE_BSC_RPC_URL_2"])
    client = get_client()

    client.command("""
        CREATE TABLE IF NOT EXISTS lumina.kol_tx_gas (
            token_addr String,
            buyer      String,
            block      UInt64,
            tx_hash    String,
            gas_gwei   Float32,
            ingested_at DateTime DEFAULT now()
        ) ENGINE = ReplacingMergeTree(ingested_at) ORDER BY (buyer, block, tx_hash)
    """)

    # Get tx hashes for top KOLs' BUY trades
    rows = client.query(f"""
        SELECT b.token_addr, b.buyer, b.block, b.tx_hash
        FROM lumina.token_buyers b
        INNER JOIN lumina.discovered_kols k ON lower(k.wallet) = lower(b.buyer)
        WHERE b.is_buy = 1
        ORDER BY b.block DESC
        LIMIT {args.max_tx}
    """).result_rows
    print(f"Fetching gas for {len(rows):,} KOL buy txs (workers={args.max_workers})")

    n_url = 0; buf = []
    n_done = 0
    t0 = time.time()
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.max_workers) as pool:
        futs = {}
        for tok, buyer, blk, txh in rows:
            url = urls[n_url % len(urls)]; n_url += 1
            futs[pool.submit(fetch_tx_gas, url, txh)] = (tok, buyer, blk, txh)
        for fut in concurrent.futures.as_completed(futs):
            tok, buyer, blk, txh = futs[fut]
            try:
                gwei = fut.result()
            except Exception:
                gwei = 0.0
            buf.append((tok, buyer, blk, txh, gwei))
            n_done += 1
            if len(buf) >= 2000:
                client.insert("kol_tx_gas", buf,
                              column_names=["token_addr","buyer","block","tx_hash","gas_gwei"])
                buf = []
            if n_done % 1000 == 0:
                el = time.time() - t0; rate = n_done/el
                eta = (len(rows)-n_done)/max(rate,0.01)
                print(f"  done={n_done}/{len(rows)} rate={rate:.0f}/s eta={eta/60:.1f}min")
    if buf:
        client.insert("kol_tx_gas", buf,
                      column_names=["token_addr","buyer","block","tx_hash","gas_gwei"])
    el = time.time() - t0
    print(f"\n=== complete: {el/60:.1f}min, {n_done} tx ===")


if __name__ == "__main__":
    main()
