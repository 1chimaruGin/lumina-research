#!/usr/bin/env python3
"""
mcap_formula_test.py - Empirically find the correct mcap formula.

Reads getTokenInfo + events at known blocks, tries multiple formula candidates,
and compares against GMGN ground truth values.
"""

import os
import json, time, math, urllib.request

RPC_URL = os.environ.get("QUICKNODE_BSC_RPC_URL", "https://bsc-dataseed.bnbchain.org")
TOKEN_MANAGER_HELPER3 = "0xF251F83e40a78868FcfA3FA4599Dad6494E46034"
PROXY_MANAGER         = "0x5c952063c7fc8610ffdb798152d69f0b9550762b"
SELECTOR_GET_TOKEN_INFO = "0x1f69565f"
TOPIC_PURCHASE = "0x7db52723a3b2cdd6164364b3b766e65e540d7be48ffa89582956d8eaebe62942"
TOPIC_SALE     = "0x0a5575b3648bae2210cee56bf33254cc1ddfbc7bf637c0af2ac18b14fb1bae19"

# GMGN ground truth
TOKENS = [
    {
        "addr": "0xcd35adece8f084d2f23646c6afed89d6e59f4444",
        "label": "90-BNB-grad (BNB pair)",
        "gmgn_initial": 8.784, "gmgn_ath": 10.28, "gmgn_grad": 90.0,
        "pre_block":  74049205,
        "from_block": 74049206,
        "peak_block": 74049219,
        "quote": "BNB",
    },
    {
        "addr": "0xab12ff158d8d3ea748675fa4a5a481a801ff4444",
        "label": "95-BNB-grad (USD1 pair)",
        "gmgn_initial": 7.145, "gmgn_ath": 10.43, "gmgn_grad": 95.34,
        "pre_block":  74054850,
        "from_block": 74054851,
        "peak_block": 74054858,
        "quote": "USD1",
    },
]


def rpc(method, params):
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    req = urllib.request.Request(RPC_URL, data=payload, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def eth_call_at(to, calldata, block):
    tag = hex(block) if isinstance(block, int) else block
    r = rpc("eth_call", [{"to": to, "data": calldata}, tag])
    if "error" in r:
        raise RuntimeError(f"eth_call@{tag}: {r['error']}")
    return r.get("result", "0x")


def get_logs(from_block, to_block):
    r = rpc("eth_getLogs", [{
        "address": PROXY_MANAGER,
        "topics": [[TOPIC_PURCHASE, TOPIC_SALE]],
        "fromBlock": hex(from_block),
        "toBlock": hex(to_block),
    }])
    return r.get("result", [])


def get_token_info(addr, block):
    a = addr.lower().removeprefix("0x").zfill(64)
    raw = eth_call_at(TOKEN_MANAGER_HELPER3, SELECTOR_GET_TOKEN_INFO + a, block).removeprefix("0x")
    n = len(raw) // 64
    words = [int(raw[i*64:(i+1)*64], 16) for i in range(n)]
    return words


def analyze(tok):
    addr = tok["addr"]
    print(f"\n{'='*72}")
    print(f"TOKEN: {addr}")
    print(f"LABEL: {tok['label']}")
    print(f"GMGN: initial={tok['gmgn_initial']} BNB, ATH={tok['gmgn_ath']} BNB, grad={tok['gmgn_grad']} BNB")
    print(f"{'='*72}")

    # ── Step 1: getTokenInfo at all three blocks ──────────────────────────────
    for label, blk in [("PRE_TRADE", tok["pre_block"]),
                       ("FIRST_TRADE", tok["from_block"]),
                       ("PEAK", tok["peak_block"])]:
        try:
            words = get_token_info(addr, blk)
        except Exception as e:
            print(f"\n{label} (block {blk}): ERROR {e}")
            continue

        print(f"\n{label} block={blk}  ({len(words)} words)")

        # Named fields from confirmed layout
        status       = words[0] if len(words) > 0 else 0
        quote_word   = words[2] if len(words) > 2 else 0
        last_price   = words[3] if len(words) > 3 else 0
        token_res    = words[7] if len(words) > 7 else 0
        total_supply = words[8] if len(words) > 8 else 0
        total_funds  = words[9] if len(words) > 9 else 0
        max_funds    = words[10] if len(words) > 10 else 0

        print(f"  word[0] status      = {status}")
        print(f"  word[2] quote       = {'BNB' if quote_word == 0 else hex(quote_word)}")
        print(f"  word[3] lastPrice   = {last_price}  → /1e9 = {last_price/1e9:.4f} BNB")
        print(f"  word[7] tokenReserve= {token_res}  = {token_res/1e18:.4f} M tokens × 1e6")
        print(f"  word[8] totalSupply = {total_supply}  = {total_supply/1e18/1e6:.0f}M tokens")
        print(f"  word[9] totalFunds  = {total_funds}  = {total_funds/1e18:.6f} BNB/USD1")
        print(f"  word[10] maxFunds   = {max_funds}  = {max_funds/1e18:.4f} BNB/USD1")

        # Compute virtual reserve from state
        circulating = total_supply - token_res
        if circulating > 0 and total_funds > 0:
            V_wei = total_funds * token_res // circulating
            V_bnb = V_wei / 1e18
            print(f"\n  [FORMULA] Computed V = totalFunds*tokenReserve/circulating = {V_bnb:.4f} BNB")
        else:
            V_bnb = None
            print(f"\n  [FORMULA] Cannot compute V (F=0 or circulating=0)")

        # V from maxFunds (the golden ratio relationship)
        phi = (1 + math.sqrt(5)) / 2
        if max_funds > 0:
            V_from_max = (max_funds / 1e18) * (3 - math.sqrt(5)) / 2
            print(f"  [FORMULA] V from maxFunds×0.382 = {V_from_max:.4f} BNB")
            grad_mcap = (V_from_max + max_funds/1e18)**2 / V_from_max
            print(f"  [CHECK]   Grad mcap at maxFunds = (V+maxF)²/V = {grad_mcap:.2f} BNB  (GMGN grad={tok['gmgn_grad']})")

        F_bnb = total_funds / 1e18

        # Try formula 1: lastPrice / 1e9
        f1 = last_price / 1e9
        print(f"\n  Formula 1: lastPrice/1e9            = {f1:.4f} BNB  (GMGN={tok['gmgn_initial'] if label=='FIRST_TRADE' else tok['gmgn_ath'] if label=='PEAK' else 'n/a'})")

        # Try formula 2: (V_from_max + F)^2 / V_from_max
        if max_funds > 0:
            V2 = V_from_max
            f2 = (V2 + F_bnb)**2 / V2 if V2 > 0 else 0
            print(f"  Formula 2: (V_max+F)²/V_max          = {f2:.4f} BNB  (V={V2:.4f})")

        # Try formula 3: (V_computed + F)^2 / V_computed
        if V_bnb:
            f3 = (V_bnb + F_bnb)**2 / V_bnb
            print(f"  Formula 3: (V_computed+F)²/V_computed = {f3:.4f} BNB  (V={V_bnb:.4f})")

        # Try formula 4: hardcoded V=4.34
        f4 = (4.34 + F_bnb)**2 / 4.34
        print(f"  Formula 4: (4.34+F)²/4.34            = {f4:.4f} BNB  (current pipeline)")

        # Try formula 5: lastPrice × totalSupply / (1e9 × 1e18)
        f5 = last_price * total_supply / (1e9 * 1e18) if total_supply > 0 else 0
        print(f"  Formula 5: lastPrice×totalSupply/1e27 = {f5:.4f} BNB")

        time.sleep(0.2)

    # ── Step 2: Fetch actual events — wider window to see all individual txs ──
    wide_from = tok["from_block"]
    wide_to   = tok["peak_block"] + 20
    print(f"\n--- ALL Events in [{wide_from}..{wide_to}] ---")
    try:
        logs = get_logs(wide_from, wide_to)
        token_events = []
        for lg in logs:
            data = lg.get("data", "").removeprefix("0x")
            if len(data) < 8 * 64:
                continue
            token_in_event = "0x" + data[0*64:1*64][24:]
            if token_in_event.lower() != addr.lower():
                continue
            is_buy = lg["topics"][0].lower() == TOPIC_PURCHASE.lower()
            last_price_ev = int(data[2*64:3*64], 16)
            tokens_out    = int(data[3*64:4*64], 16)
            bnb_in        = int(data[4*64:5*64], 16)
            token_res_ev  = int(data[6*64:7*64], 16)
            total_funds_ev= int(data[7*64:8*64], 16)
            blk = int(lg["blockNumber"], 16)
            token_events.append({
                "block": blk, "is_buy": is_buy,
                "last_price_ev": last_price_ev,
                "tokens_out": tokens_out,
                "bnb_in": bnb_in,
                "token_res": token_res_ev,
                "total_funds": total_funds_ev,
            })

        is_usd1 = (tok["quote"] == "USD1")
        BNB_PRICE = 731.0  # approximate for Jan 2026 blocks

        print(f"  Found {len(token_events)} events for this token")
        print(f"  {'blk':>9} {'dir':4} {'F(quote)':>12} {'LP/1e9':>10} {'mcap_bnb':>10} {'qIn':>10}  note")
        for ev in token_events[:20]:
            F = ev["total_funds"] / 1e18
            LP = ev["last_price_ev"]
            quote_in = ev["bnb_in"] / 1e18

            if is_usd1:
                mcap_bnb = LP / 1e9 / BNB_PRICE
                unit = "USD"
            else:
                mcap_bnb = LP / 1e9
                unit = "BNB"

            tag = "BUY " if ev["is_buy"] else "SELL"

            # Flag matches to GMGN ground truth
            note = ""
            if abs(mcap_bnb - tok["gmgn_initial"]) < 0.1:
                note = f"  ← GMGN initial={tok['gmgn_initial']}"
            elif abs(mcap_bnb - tok["gmgn_ath"]) < 0.15:
                note = f"  ← GMGN ATH={tok['gmgn_ath']}"

            print(f"  {ev['block']:>9} {tag} {F:>12.4f}{unit[:3]} {LP/1e9:>10.4f} {mcap_bnb:>10.4f}BNB {quote_in:>10.4f}{unit[:3]}{note}")
    except Exception as e:
        print(f"  ERROR fetching events: {e}")

    time.sleep(0.5)


def main():
    for tok in TOKENS:
        analyze(tok)
    print("\nDone.")


if __name__ == "__main__":
    main()
