"""
eth_multi_kol_pnl.py — realistic P&L estimation for ETH multi-KOL copy strategy.

Builds on eth_kol_latency_test.py but expanded:
  - All 4 KOLs (A, C, D, I)
  - All multi-KOL (≥2) tokens from existing 30-day scan (251 tokens)
  - Reconstructs price timeline from Uniswap V2 swap events
  - Computes:
      * KOL entry price (their fill)
      * Our entry price at +1 block (our realistic latency)
      * Token's PEAK price in next ~30 minutes (150 blocks)
      * Realized P&L if we entered at +1blk, exited at peak (best case)
      * Realized P&L with mechanical exits (SL=30%, TP=2x, hold=150 blocks)
  - Aggregates: per-KOL stats, $/day projection at $175 (0.05 ETH) position
"""
import csv, json, sys, time, urllib.request
from collections import defaultdict
from itertools import count
from pathlib import Path

ROOT = Path("/home/kyi/LuminaV2/onchain/research")
ETH_USD = 3500.0  # rough ETH price for USD conversion
POS_ETH = 0.05    # min position to overcome gas
GAS_RT_USD = 10.0 # round-trip gas at typical rates

V2_FACTORY = "0x5C69bEe701ef814a2B6a3EDD4B1652CB9cc5aA6f"
WETH       = "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2"
SEL_GET_PAIR = "0xe6a43905"
SEL_TOKEN0   = "0x0dfe1681"
TOPIC_SWAP   = "0xd78ad95fa46c994b6551d0da85fc275fe613ce37657fb8d5e3d130840159d822"
TOPIC_TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"

KOLS = {
    "A": "0xbf004bff64725914ee36d03b87d6965b0ced4903",
    "C": "0x7a2363a401b2340c7941dd2eeff0196a5078d2e6",
    "D": "0x2ce9d43d1cba6ae31d7f07bfe0098dfa2d833373",
    "I": "0x077b9981bc8a2ca417cea41861111da63266988b",
}
KOL_BY_ADDR = {v.lower(): k for k, v in KOLS.items()}
RPCS = ["https://eth.drpc.org", "https://ethereum-rpc.publicnode.com", "https://eth.llamarpc.com"]
_id = count(1)


def rpc(url, method, params, timeout=30):
    body = json.dumps({"jsonrpc": "2.0", "id": next(_id), "method": method, "params": params}).encode()
    req = urllib.request.Request(url, data=body, headers={
        "Content-Type": "application/json", "User-Agent": "lumina/0.1",
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def rpc_retry(method, params, timeout=30, max_attempts=3):
    last = None
    for attempt in range(max_attempts):
        for url in RPCS:
            try:
                r = rpc(url, method, params, timeout)
                if "error" in r:
                    last = r["error"]; continue
                return r.get("result")
            except Exception as e:
                last = e; continue
        time.sleep(0.3 + attempt)
    return None


def get_pair(token):
    data = SEL_GET_PAIR + "000000000000000000000000" + WETH[2:].lower() + \
           "000000000000000000000000" + token[2:].lower()
    res = rpc_retry("eth_call", [{"to": V2_FACTORY, "data": data}, "latest"])
    if not res or res == "0x" + "0" * 64: return None
    return "0x" + res[-40:]


def get_token0(pair):
    res = rpc_retry("eth_call", [{"to": pair, "data": SEL_TOKEN0}, "latest"])
    if not res: return None
    return "0x" + res[-40:].lower()


def parse_swap(log):
    d = log["data"][2:]
    if len(d) < 256: return None
    return {
        "block": int(log["blockNumber"], 16),
        "tx": log["transactionHash"],
        "log_index": int(log["logIndex"], 16),
        "amount0In":  int(d[0:64], 16),
        "amount1In":  int(d[64:128], 16),
        "amount0Out": int(d[128:192], 16),
        "amount1Out": int(d[192:256], 16),
        "to": "0x" + log["topics"][2][26:].lower(),
    }


def amounts_eth_token(s, weth_is_t0):
    if weth_is_t0:
        return s["amount0In"], s["amount0Out"], s["amount1In"], s["amount1Out"]
    return s["amount1In"], s["amount1Out"], s["amount0In"], s["amount0Out"]


def main():
    # Load existing KOL data
    print("Loading existing KOL ETH activity…")
    kol_first_buys = defaultdict(dict)   # kol → token → first_buy_block
    kol_first_sells = defaultdict(dict)  # kol → token → first_sell_block
    with open("/home/kyi/LuminaV2/onchain/eth-meme-snipe/data/kol_trade_timeline.jsonl") as f:
        for line in f:
            ev = json.loads(line)
            k, t, b = ev["kol"], ev["token"], ev["block"]
            if ev["dir"] == "in":
                if t not in kol_first_buys[k] or b < kol_first_buys[k][t]:
                    kol_first_buys[k][t] = b
            else:
                if t not in kol_first_sells[k] or b < kol_first_sells[k][t]:
                    kol_first_sells[k][t] = b

    # Multi-KOL tokens
    token_kols = defaultdict(set)
    for k, toks in kol_first_buys.items():
        for t in toks: token_kols[t].add(k)
    multi_tokens = [t for t, kls in token_kols.items() if len(kls) >= 2]
    print(f"  {len(multi_tokens):,} tokens with ≥2 KOLs converged")

    # Process each
    results = []
    pair_cache = {}
    t0 = time.time()
    for i, token in enumerate(multi_tokens):
        try:
            # First-KOL-to-buy on this token
            buyers = [(k, kol_first_buys[k][token]) for k in token_kols[token] if token in kol_first_buys[k]]
            if not buyers: continue
            first_kol, kol_block = min(buyers, key=lambda x: x[1])
            kol_addr = KOLS[first_kol].lower()

            pair = pair_cache.get(token)
            if pair is None:
                pair = get_pair(token)
                pair_cache[token] = pair
            if not pair: continue
            t0_addr = get_token0(pair)
            weth_t0 = (t0_addr == WETH.lower()) if t0_addr else None
            if weth_t0 is None: continue

            # Scan swaps in window: kol_block - 5 to kol_block + 150 (~30 min)
            fb, tb = kol_block - 5, kol_block + 150
            logs = rpc_retry("eth_getLogs", [{
                "address": pair, "fromBlock": hex(fb), "toBlock": hex(tb),
                "topics": [TOPIC_SWAP],
            }])
            swaps = sorted([parse_swap(lg) for lg in (logs or []) if parse_swap(lg)],
                           key=lambda s: (s["block"], s["log_index"]))
            if not swaps: continue

            # KOL's swap = at kol_block where KOL is `to`
            kol_swaps = [s for s in swaps if s["block"] == kol_block and s["to"] == kol_addr]
            if not kol_swaps:
                # Fallback: any swap at kol_block (KOL might have used aggregator → not direct `to`)
                kol_swaps = [s for s in swaps if s["block"] == kol_block]
                if not kol_swaps: continue
            kol_s = kol_swaps[0]
            e_in, e_out, t_in, t_out = amounts_eth_token(kol_s, weth_t0)
            if e_in == 0 or t_out == 0: continue
            kol_eth_in = e_in / 1e18
            kol_token_out = t_out  # raw
            kol_entry_price = e_in / t_out  # eth-wei per token-wei

            # +1 block: our entry (first swap at >= kol_block + 1)
            our_swaps = [s for s in swaps if s["block"] >= kol_block + 1]
            if not our_swaps: continue
            our_s = our_swaps[0]
            oe_in, oe_out, ot_in, ot_out = amounts_eth_token(our_s, weth_t0)
            if oe_in > 0 and ot_out > 0:
                our_entry_price = oe_in / ot_out
            elif oe_out > 0 and ot_in > 0:
                our_entry_price = oe_out / ot_in
            else:
                continue

            # Peak token price in window (highest eth/token from any subsequent swap)
            peak_price = max(kol_entry_price, our_entry_price)
            for s in swaps:
                if s["block"] <= our_s["block"]: continue
                ein, eout, tin, tout = amounts_eth_token(s, weth_t0)
                if ein > 0 and tout > 0:
                    p = ein / tout
                elif eout > 0 and tin > 0:
                    p = eout / tin
                else: continue
                if p > peak_price:
                    peak_price = p
            # Realized P&L if we exit at peak from our_entry_price
            # gross = (peak/our_entry - 1)
            gross = peak_price / our_entry_price - 1.0
            # Apply 1% fee/side, no slip model (Uniswap deterministic, but slip from price impact)
            # net = (1+gross) * (1 - fee_in) * (1 - fee_out) - 1
            net_pct = (1 + gross) * 0.99 * 0.99 - 1
            # Position size 0.05 ETH = $175
            position_usd = POS_ETH * ETH_USD
            net_pnl_at_peak = net_pct * position_usd - GAS_RT_USD

            # Mechanical exit: SL=30%, TP=2x, hold=150 blocks
            sl_p = our_entry_price * 0.7
            tp_p = our_entry_price * 2.0
            mech_exit_price = None
            mech_reason = "end"
            for s in swaps:
                if s["block"] <= our_s["block"]: continue
                ein, eout, tin, tout = amounts_eth_token(s, weth_t0)
                if ein > 0 and tout > 0:
                    p = ein / tout
                elif eout > 0 and tin > 0:
                    p = eout / tin
                else: continue
                if p <= sl_p:
                    mech_exit_price = p; mech_reason = "sl"; break
                if p >= tp_p:
                    mech_exit_price = tp_p; mech_reason = "tp"; break
            if mech_exit_price is None and swaps:
                last = swaps[-1]
                ein, eout, tin, tout = amounts_eth_token(last, weth_t0)
                if ein > 0 and tout > 0: mech_exit_price = ein/tout
                elif eout > 0 and tin > 0: mech_exit_price = eout/tin
            if mech_exit_price:
                gross_m = mech_exit_price / our_entry_price - 1.0
                net_m = (1+gross_m) * 0.99 * 0.99 - 1
                net_pnl_mech = net_m * position_usd - GAS_RT_USD
            else:
                net_pnl_mech = -GAS_RT_USD
                mech_reason = "no_exit"

            slip_at_b1 = (our_entry_price / kol_entry_price - 1) * 100
            results.append({
                "token": token,
                "first_kol": first_kol,
                "kol_block": kol_block,
                "kol_eth_in": round(kol_eth_in, 4),
                "slip_b1_pct": round(slip_at_b1, 2),
                "peak_x_from_our_entry": round(peak_price / our_entry_price, 3),
                "net_pnl_at_peak": round(net_pnl_at_peak, 2),
                "net_pnl_mech": round(net_pnl_mech, 2),
                "mech_reason": mech_reason,
                "n_kols": len(token_kols[token]),
            })
            if (i+1) % 10 == 0:
                el = time.time() - t0
                rate = (i+1)/el
                eta = (len(multi_tokens) - i - 1)/max(0.1, rate)
                print(f"  [{i+1}/{len(multi_tokens)}] valid={len(results)} rate={rate:.1f}/s eta={eta:.0f}s",
                      flush=True)
            time.sleep(0.1)
        except Exception as e:
            continue

    print(f"\n=== ETH multi-KOL backtest ({len(results)} valid tokens) ===\n")
    if not results: return

    # Aggregate
    def quant(xs, q):
        s = sorted(xs); return s[int(q*(len(s)-1))] if s else 0
    slips = [r["slip_b1_pct"] for r in results]
    pnls_peak = [r["net_pnl_at_peak"] for r in results]
    pnls_mech = [r["net_pnl_mech"] for r in results]
    print(f"Slippage at +1 block:")
    print(f"  p25={quant(slips,0.25):+.1f}%  p50={quant(slips,0.50):+.1f}%  "
          f"p75={quant(slips,0.75):+.1f}%  p90={quant(slips,0.90):+.1f}%")
    print()
    print(f"P&L if we exit at PEAK (best case):")
    pos = sum(1 for p in pnls_peak if p > 0)
    print(f"  n={len(pnls_peak)}  total=${sum(pnls_peak):,.0f}  /trade=${sum(pnls_peak)/len(pnls_peak):+.2f}  "
          f"win%={100*pos/len(pnls_peak):.1f}%  $/day(30d)=${sum(pnls_peak)/30:+.2f}")
    print()
    print(f"P&L with MECHANICAL exit (SL30%/TP2x/hold150):")
    pos_m = sum(1 for p in pnls_mech if p > 0)
    print(f"  n={len(pnls_mech)}  total=${sum(pnls_mech):,.0f}  /trade=${sum(pnls_mech)/len(pnls_mech):+.2f}  "
          f"win%={100*pos_m/len(pnls_mech):.1f}%  $/day(30d)=${sum(pnls_mech)/30:+.2f}")
    print()
    print(f"Per-KOL breakdown (mechanical exit):")
    by_kol = defaultdict(list)
    for r in results: by_kol[r["first_kol"]].append(r["net_pnl_mech"])
    for k in sorted(by_kol):
        ps = by_kol[k]
        wp = 100*sum(1 for p in ps if p>0)/len(ps)
        print(f"  {k}: n={len(ps):>3} total=${sum(ps):,.0f}  /trade=${sum(ps)/len(ps):+.2f}  win%={wp:.1f}%")
    print()
    # Reasons
    reasons = defaultdict(int)
    for r in results: reasons[r["mech_reason"]] += 1
    print(f"Exit reasons: {dict(reasons)}")
    out = ROOT / "2026-05-01_eth_multi_kol_pnl.csv"
    with open(out, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(results[0].keys()))
        w.writeheader()
        w.writerows(results)
    print(f"\nSaved {out}")


if __name__ == "__main__":
    main()
