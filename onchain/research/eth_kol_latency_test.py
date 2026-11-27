"""
eth_kol_latency_test.py — does the BSC mempool finding generalize to ETH?

Key difference: ETH block time = 12s. BSC = 0.45s.
On BSC, +1 block latency = +49% mcap. On ETH, +1 block = +12 seconds.

Test: for each (KOL, token) where KOL bought on Uniswap V2:
  1. Find the Uniswap V2 pair address (factory.getPair(WETH, token))
  2. Scan Swap events on pair around KOL's buy block
  3. Compute entry price at:
        - KOL's block (their fill)
        - +1 block (12s later, our realistic WSS+geographic latency)
        - +2 blocks (24s)
  4. Compare slippage cost per latency tier

Uses public ETH RPCs (free, but rate-limited).
"""
import csv, json, sys, time, urllib.request
from collections import defaultdict
from itertools import count
from pathlib import Path

ROOT = Path("/home/kyi/LuminaV2/onchain/research")

# Uniswap V2 factory + WETH on ETH mainnet
V2_FACTORY = "0x5C69bEe701ef814a2B6a3EDD4B1652CB9cc5aA6f"
WETH       = "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2"
SEL_GET_PAIR = "0xe6a43905"  # getPair(address,address)
TOPIC_SWAP   = "0xd78ad95fa46c994b6551d0da85fc275fe613ce37657fb8d5e3d130840159d822"

# KOLs (same addresses as kols.json)
KOLS = {
    "A": "0xbf004bff64725914ee36d03b87d6965b0ced4903",
    "C": "0x7a2363a401b2340c7941dd2eeff0196a5078d2e6",
    "D": "0x2ce9d43d1cba6ae31d7f07bfe0098dfa2d833373",
    "I": "0x077b9981bc8a2ca417cea41861111da63266988b",
}

RPCS = ["https://eth.drpc.org", "https://ethereum-rpc.publicnode.com", "https://eth.llamarpc.com"]
_id = count(1)


def rpc(url, method, params, timeout=30):
    body = json.dumps({"jsonrpc": "2.0", "id": next(_id), "method": method, "params": params}).encode()
    req = urllib.request.Request(url, data=body, headers={
        "Content-Type": "application/json",
        "User-Agent": "lumina-research/0.1",
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def rpc_with_retry(method, params, timeout=30, max_attempts=3):
    last_err = None
    for attempt in range(max_attempts):
        for url in RPCS:
            try:
                r = rpc(url, method, params, timeout)
                if "error" in r:
                    last_err = r["error"]
                    continue
                return r.get("result")
            except Exception as e:
                last_err = e
                continue
        time.sleep(0.5 + attempt)
    raise RuntimeError(f"all RPCs failed: {last_err}")


def get_pair(token_addr):
    """factory.getPair(WETH, token) → pair address."""
    data = SEL_GET_PAIR + "000000000000000000000000" + WETH[2:].lower() + \
           "000000000000000000000000" + token_addr[2:].lower()
    res = rpc_with_retry("eth_call", [{"to": V2_FACTORY, "data": data}, "latest"])
    if not res or res == "0x" + "0" * 64:
        return None
    return "0x" + res[-40:]


def parse_swap(log):
    """Decode Uniswap V2 Swap event log.
    event Swap(address indexed sender, uint amount0In, uint amount1In,
               uint amount0Out, uint amount1Out, address indexed to)
    Returns dict with amounts (in raw wei).
    """
    data = log["data"][2:]
    if len(data) < 256: return None
    return {
        "block": int(log["blockNumber"], 16),
        "tx": log["transactionHash"],
        "log_index": int(log["logIndex"], 16),
        "amount0In":  int(data[0:64], 16),
        "amount1In":  int(data[64:128], 16),
        "amount0Out": int(data[128:192], 16),
        "amount1Out": int(data[192:256], 16),
        "sender": "0x" + log["topics"][1][26:].lower(),
        "to": "0x" + log["topics"][2][26:].lower(),
    }


def compute_eth_token_amounts(swap, weth_is_token0):
    """Compute (eth_in, eth_out, token_in, token_out) given which side is WETH."""
    if weth_is_token0:
        return swap["amount0In"], swap["amount0Out"], swap["amount1In"], swap["amount1Out"]
    else:
        return swap["amount1In"], swap["amount1Out"], swap["amount0In"], swap["amount0Out"]


def get_token0(pair_addr):
    """Call pair.token0() → address."""
    res = rpc_with_retry("eth_call", [{"to": pair_addr, "data": "0x0dfe1681"}, "latest"])
    if not res: return None
    return "0x" + res[-40:].lower()


def main():
    # Load existing KOL→token first-buy data
    print("Loading existing KOL ETH activity from prior scan…")
    kol_first_buys = defaultdict(dict)  # kol → token → first_buy_block
    with open("/home/kyi/LuminaV2/onchain/eth-meme-snipe/data/kol_trade_timeline.jsonl") as f:
        for line in f:
            ev = json.loads(line)
            kol = ev["kol"]
            tok = ev["token"]
            blk = ev["block"]
            if ev["dir"] == "in":  # received tokens = bought
                cur = kol_first_buys[kol].get(tok)
                if cur is None or blk < cur:
                    kol_first_buys[kol][tok] = blk
    for k in KOLS:
        print(f"  {k}: {len(kol_first_buys.get(k, {})):,} tokens bought")

    # Pick top 30 D-tokens by activity (where D bought) — focused test
    print("\nSelecting top D-tokens by activity for focused test…")
    d_tokens = sorted(kol_first_buys["D"].items(), key=lambda x: x[1], reverse=True)[:30]
    print(f"  testing {len(d_tokens)} of D's tokens")

    # For each: find pair, scan swaps, compute KOL entry vs +1/+2/+5 block entries
    results = []
    t0 = time.time()
    for i, (token, kol_buy_block) in enumerate(d_tokens):
        try:
            pair = get_pair(token)
            if not pair:
                continue
            t0_addr = get_token0(pair)
            weth_is_t0 = (t0_addr.lower() == WETH.lower())
            # Scan ±10 blocks around KOL's buy
            fb, tb = kol_buy_block - 5, kol_buy_block + 30
            logs = rpc_with_retry("eth_getLogs", [{
                "address": pair,
                "fromBlock": hex(fb), "toBlock": hex(tb),
                "topics": [TOPIC_SWAP],
            }])
            swaps = [parse_swap(lg) for lg in (logs or []) if parse_swap(lg)]
            if not swaps:
                continue
            # KOL's swap = the one at kol_buy_block from KOL_D address
            kol_swaps = [s for s in swaps if s["block"] == kol_buy_block and s["to"].lower() == KOLS["D"]]
            if not kol_swaps:
                # Maybe routed via aggregator — KOL's tx wouldn't be `to`. Try `sender` or different block.
                kol_swaps = [s for s in swaps if s["block"] == kol_buy_block]
                if not kol_swaps:
                    continue
            kol_swap = kol_swaps[0]
            eth_in, eth_out, tk_in, tk_out = compute_eth_token_amounts(kol_swap, weth_is_t0)
            if eth_in == 0 or tk_out == 0:
                continue
            kol_price = eth_in / tk_out  # ETH per token (raw wei)

            # Find first swap at +1, +2, +5 blocks (after KOL)
            entries = {0: kol_price}
            for lat in (1, 2, 5):
                target_block = kol_buy_block + lat
                later_swaps = [s for s in swaps
                               if s["block"] >= target_block]
                if later_swaps:
                    later_swaps.sort(key=lambda s: (s["block"], s["log_index"]))
                    s = later_swaps[0]
                    e_in, e_out, t_in, t_out = compute_eth_token_amounts(s, weth_is_t0)
                    if e_in > 0 and t_out > 0:
                        entries[lat] = e_in / t_out
                    elif e_out > 0 and t_in > 0:  # someone selling = price impact
                        entries[lat] = e_out / t_in
            slip_pcts = {lat: (entries[lat]/kol_price - 1)*100 for lat in entries if lat > 0}
            results.append({
                "token": token,
                "block": kol_buy_block,
                "kol_price_wei": kol_price,
                **{f"price_lat{l}": entries.get(l, None) for l in (1, 2, 5)},
                **{f"slip_lat{l}_pct": slip_pcts.get(l, None) for l in (1, 2, 5)},
            })
            if (i + 1) % 5 == 0:
                print(f"  [{i+1}/{len(d_tokens)}] in {time.time()-t0:.0f}s", flush=True)
        except Exception as e:
            print(f"  token {token[:10]} failed: {e}")
            continue
        time.sleep(0.2)  # be nice to public RPC

    print(f"\nProcessed {len(results)} tokens with valid data")

    # Aggregate
    if results:
        slips_1 = [r["slip_lat1_pct"] for r in results if r.get("slip_lat1_pct") is not None]
        slips_2 = [r["slip_lat2_pct"] for r in results if r.get("slip_lat2_pct") is not None]
        slips_5 = [r["slip_lat5_pct"] for r in results if r.get("slip_lat5_pct") is not None]
        def quant(xs, q):
            s = sorted(xs)
            return s[int(q*(len(s)-1))] if s else 0
        print(f"\n=== ETH slippage by latency (D's first buy → +N blocks later) ===")
        print(f"{'latency':>10} {'n':>5} {'p25':>8} {'p50':>8} {'p75':>8} {'p90':>8} {'mean':>8}")
        for lat, xs in [(1, slips_1), (2, slips_2), (5, slips_5)]:
            secs = lat * 12
            mean = sum(xs)/len(xs) if xs else 0
            print(f"  +{lat}blk ({secs:>2}s) {len(xs):>5} "
                  f"{quant(xs,0.25):>+7.2f}% {quant(xs,0.50):>+7.2f}% "
                  f"{quant(xs,0.75):>+7.2f}% {quant(xs,0.90):>+7.2f}% {mean:>+7.2f}%")

    # Save
    out = ROOT / "2026-05-01_eth_latency_test.csv"
    if results:
        with open(out, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(results[0].keys()))
            w.writeheader()
            w.writerows(results)
        print(f"\nSaved {out}")


if __name__ == "__main__":
    main()
