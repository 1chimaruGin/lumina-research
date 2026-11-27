"""
scan_pair_creation.py — for each KOL-touched token, find its Uniswap V2 pair
creation block. Computes time-from-launch-to-KOL-entry per token.

Output: data/kol_token_timeline.csv
"""
import argparse, csv, json, os, sys, time, urllib.request
from collections import defaultdict
from itertools import count
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Uniswap V2
V2_FACTORY = "0x5c69bee701ef814a2b6a3edd4b1652cb9cc5aa6f"
V2_PAIR_CREATED_TOPIC = "0x0d3648bd0f6ba80134a33ba9275ac585d9d315f0ad8355cddefde31afa28d0e9"
WETH = "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2"

# Uniswap V3
V3_FACTORY = "0x1f98431c8ad98523631ae4a59f267346ea31f984"
V3_POOL_CREATED_TOPIC = "0x783cca1c0412dd0d695e784568c96da2e9c22ff989357a2e8b1d9b2b4e6b7118"

RPCS = ["https://eth.drpc.org", "https://ethereum-rpc.publicnode.com"]
_id = count(1)


def rpc(url, method, params, timeout=30):
    body = json.dumps({"jsonrpc":"2.0","id":next(_id),"method":method,"params":params}).encode()
    req = urllib.request.Request(url, data=body, headers={
        "Content-Type":"application/json","User-Agent":"lumina-research/0.1"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def find_v2_pair(token: str, weth: str = WETH, search_blocks: int = 90 * 7200):
    """Find V2 pair creation event for token + WETH. Returns (block, pair) or None."""
    pad_token = "0x000000000000000000000000" + token[2:].lower()
    pad_weth  = "0x000000000000000000000000" + weth[2:].lower()
    # PairCreated: topics = [topic0, token0, token1]; need to query both orderings
    for url in RPCS:
        for t1, t2 in [(pad_token, pad_weth), (pad_weth, pad_token)]:
            try:
                cur = int(rpc(url, "eth_blockNumber", [])["result"], 16)
                fb = max(0, cur - search_blocks)
                res = rpc(url, "eth_getLogs", [{
                    "address": V2_FACTORY,
                    "fromBlock": hex(fb), "toBlock": hex(cur),
                    "topics": [V2_PAIR_CREATED_TOPIC, t1, t2],
                }])
                if "error" in res: continue
                logs = res.get("result", [])
                if logs:
                    lg = logs[0]
                    return int(lg["blockNumber"], 16), lg["data"][:66]  # pair address in data
            except Exception:
                continue
    return None, None


def get_block_ts(url: str, block: int):
    res = rpc(url, "eth_getBlockByNumber", [hex(block), False])
    if "result" in res and res["result"]:
        return int(res["result"]["timestamp"], 16)
    return 0


def main():
    inp = ROOT / "data" / "kol_tokens_identified.csv"
    raw = ROOT / "data" / "kol_token_flow.jsonl"
    out = ROOT / "data" / "kol_token_timeline.csv"

    rows = list(csv.DictReader(open(inp)))
    # Focus on multi-KOL tokens (≥2 KOLs hit them)
    multi = [r for r in rows if int(r["kol_count"]) >= 2]
    print(f"Tokens with ≥2 KOLs: {len(multi)}")

    # For each token, find first KOL buy from raw events
    token_first_buy = defaultdict(dict)  # token → {kol: first_block}
    with open(raw) as f:
        for line in f:
            ev = json.loads(line)
            tok = ev["token"]
            if ev["dir"] != "in": continue  # only buys (KOL receives token)
            kol = ev["kol"]
            blk = ev["block"]
            if kol not in token_first_buy[tok] or blk < token_first_buy[tok][kol]:
                token_first_buy[tok][kol] = blk

    # Find pair creation block for each multi-KOL token
    out_rows = ["token,symbol,name,n_kols,kols,swaps,pair_block,first_kol_buys,blocks_to_first_kol"]
    t0 = time.time()
    for i, r in enumerate(multi):
        tok = r["token"]
        pair_blk, _ = find_v2_pair(tok)
        kol_buys = token_first_buy.get(tok, {})
        first_kol_block = min(kol_buys.values()) if kol_buys else None
        delta = (first_kol_block - pair_blk) if (pair_blk and first_kol_block) else None
        kol_buy_str = ";".join(f"{k}:{v}" for k, v in sorted(kol_buys.items(), key=lambda x: x[1]))
        out_rows.append(
            f'{tok},"{r["symbol"]}","{r["name"]}",{r["kol_count"]},'
            f'"{r["kols"]}",{r["swaps"]},{pair_blk or ""},'
            f'"{kol_buy_str}",{delta if delta is not None else ""}'
        )
        if (i+1) % 5 == 0:
            print(f"  {i+1}/{len(multi)} done ({(i+1)/(time.time()-t0):.1f}/s)", flush=True)

    out.write_text("\n".join(out_rows) + "\n")
    print(f"\nWrote {out}")
    # Preview top hits with timing
    print()
    print("=== Timeline: first KOL buy relative to pair creation ===")
    print("(positive = KOL bought N blocks AFTER launch)")
    print()
    for line in out_rows[1:]:
        parts = line.split(",")
        sym = parts[1].strip('"')
        n_kols = parts[3]
        if int(n_kols) < 3: continue
        delta = parts[-1]
        kols = parts[4].strip('"')
        if delta and delta != "":
            d = int(delta)
            secs = d * 12  # ETH ~12s/block
            print(f"  {sym[:14]:>14}  kols={kols:<8}  Δblocks={d:>6}  (~{secs/60:.1f}min after launch)")


if __name__ == "__main__":
    main()
