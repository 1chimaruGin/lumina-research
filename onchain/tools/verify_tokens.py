#!/usr/bin/env python3
"""
verify_tokens.py — Verify mcap formula against GMGN ground truth.

Approach:
  - Call TOKEN_MANAGER_HELPER3.getTokenInfo at HISTORICAL block (not "latest")
  - Read word[3] = lastPrice_raw
  - Compute mcap_bnb = lastPrice_raw / 1e9  (BNB-quoted)
  - Compute mcap_bnb = lastPrice_raw / 1e9 / BNB_PRICE_USD  (USD1-quoted)
  - Compare against GMGN ground truth

GMGN Ground Truth:
  0xab12ff (USD1): initial ~7.145 BNB, ATH 10.43 BNB, low 6.63 BNB, grad 95.34 BNB
  0xcd35ad (BNB):  initial  8.784 BNB, entry ~9.5, ATH 10.28 BNB, low 8.36 BNB, grad 90 BNB
  0x444433 (BNB):  initial 16.12 BNB, entry ~18, ATH 36.05 BNB, low 15.57 BNB, grad 250 BNB
  0x444445 (BNB):  initial ~16.62 BNB, entry ~17.27, ATH 18.7 BNB, grad 250 BNB
"""

import os
import json
import sys
import time
import urllib.request

RPC_URL = os.environ.get("QUICKNODE_BSC_RPC_URL", "https://bsc-dataseed.bnbchain.org")

TOKEN_MANAGER_HELPER3 = "0xF251F83e40a78868FcfA3FA4599Dad6494E46034"
PROXY_MANAGER         = "0x5c952063c7fc8610ffdb798152d69f0b9550762b"

SELECTOR_GET_TOKEN_INFO = "0x1f69565f"

TOPIC_PURCHASE = "0x7db52723a3b2cdd6164364b3b766e65e540d7be48ffa89582956d8eaebe62942"
TOPIC_SALE     = "0x0a5575b3648bae2210cee56bf33254cc1ddfbc7bf637c0af2ac18b14fb1bae19"

BNB_PRICE_USD = 600.0

TOKENS = [
    {
        "addr":       "0xab12ff158d8d3ea748675fa4a5a481a801ff4444",
        "from_block": 74054851,
        "to_block":   74054976,
        "note":       "USD1 quote — GMGN: initial 7.145 BNB, ATH 10.43, grad 95.34",
        "gmgn": {"initial": 7.145, "ath": 10.43, "low": 6.63, "grad": 95.34},
    },
    {
        "addr":       "0xcd35adece8f084d2f23646c6afed89d6e59f4444",
        "from_block": 74049206,
        "to_block":   74049334,
        "note":       "BNB quote  — GMGN: initial 8.784 BNB, entry 9.5, ATH 10.28, grad 90",
        "gmgn": {"initial": 8.784, "entry": 9.5, "ath": 10.28, "low": 8.36, "grad": 90.0},
    },
    {
        "addr":       "0x444433ef3de824cd359914f1279ca825c69b2ae1",
        "from_block": 92_700_000,
        "to_block":   92_730_000,
        "note":       "BNB quote  — GMGN: initial 16.12 BNB, entry 18, ATH 36.05, grad 250",
        "gmgn": {"initial": 16.12, "entry": 18.0, "ath": 36.05, "low": 15.57, "grad": 250.0},
    },
    {
        "addr":       "0x444445e71eb6dca859d802b887ead4db23c1a1b6",
        "from_block": 92_680_000,
        "to_block":   92_710_000,
        "note":       "BNB quote  — GMGN: initial 16.62 BNB, entry 17.27, ATH 18.7, grad 250",
        "gmgn": {"initial": 16.62, "entry": 17.27, "ath": 18.7, "grad": 250.0},
    },
    {
        "addr":       "0x444441f436fc5ee57eef16b3f454be563490ea76",
        "from_block": 92_680_000,
        "to_block":   92_710_000,
        "note":       "BNB quote  — block est ~92,693,000",
        "gmgn": {},
    },
]


def rpc(method: str, params: list) -> dict:
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    req = urllib.request.Request(RPC_URL, data=payload, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read())


def eth_call_at(to: str, calldata: str, block) -> str:
    """Call eth_call at a specific block (int or 'latest')."""
    block_tag = hex(block) if isinstance(block, int) else block
    r = rpc("eth_call", [{"to": to, "data": calldata}, block_tag])
    if "error" in r:
        raise RuntimeError(f"eth_call@{block_tag}: {r['error']}")
    return r.get("result", "0x")


def eth_get_logs_chunk(from_block: int, to_block: int) -> list:
    r = rpc("eth_getLogs", [{
        "address":   PROXY_MANAGER,
        "topics":    [[TOPIC_PURCHASE, TOPIC_SALE]],
        "fromBlock": hex(from_block),
        "toBlock":   hex(to_block),
    }])
    if "error" in r:
        raise RuntimeError(f"eth_getLogs: {r['error']}")
    return r.get("result", [])


def fetch_logs_chunked(from_block: int, to_block: int, chunk: int = 500) -> list:
    all_logs = []
    s = from_block
    while s <= to_block:
        e = min(s + chunk - 1, to_block)
        try:
            all_logs.extend(eth_get_logs_chunk(s, e))
        except Exception as ex:
            if chunk > 50:
                all_logs.extend(fetch_logs_chunked(s, e, chunk // 2))
            else:
                print(f"  [warn] skipping {s}-{e}: {ex}")
        s = e + 1
        time.sleep(0.1)
    return all_logs


def word(raw: str, i: int) -> str:
    return raw[i*64:(i+1)*64]


def word_int(raw: str, i: int) -> int:
    return int(word(raw, i), 16)


def get_token_info_at(token_addr: str, block) -> dict:
    """Call getTokenInfo at a specific block. Returns decoded dict."""
    a = token_addr.lower().removeprefix("0x").zfill(64)
    calldata = SELECTOR_GET_TOKEN_INFO + a
    result_hex = eth_call_at(TOKEN_MANAGER_HELPER3, calldata, block)
    raw = result_hex.removeprefix("0x")
    n = len(raw) // 64
    if n < 4:
        return {"error": f"only {n} words"}

    quote_word = word(raw, 2)
    quote_is_bnb = all(c == '0' for c in quote_word)
    quote_addr   = None if quote_is_bnb else ("0x" + quote_word[24:].lower())

    last_price_raw = word_int(raw, 3)

    # mcap formula from kol_monitor.cpp:
    # curr_mcap_usd = last_price_raw / 1e9 * qp
    # where qp = bnb_price (BNB quote) or 1.0 (USD1 quote)
    if quote_is_bnb:
        mcap_bnb = last_price_raw / 1e9
    else:
        mcap_usd = last_price_raw / 1e9
        mcap_bnb = mcap_usd / BNB_PRICE_USD

    result = {
        "quote_is_bnb":   quote_is_bnb,
        "quote_addr":     quote_addr,
        "last_price_raw": last_price_raw,
        "mcap_bnb":       mcap_bnb,
        "n_words":        n,
    }

    if n >= 11:
        result["status"]      = word_int(raw, 0)
        result["launch_time"] = word_int(raw, 6)
        result["token_reserve"] = word_int(raw, 7)
        result["total_funds"]   = word_int(raw, 9)
        result["max_funds"]     = word_int(raw, 10)

        mf = result["max_funds"]
        if quote_is_bnb:
            result["max_funds_bnb"] = mf / 1e18
        else:
            result["max_funds_bnb"] = (mf / 1e18) / BNB_PRICE_USD

    return result


def parse_events(logs: list, token_addr: str, is_bnb: bool) -> list:
    token_lower = token_addr.lower()
    events = []
    for log in logs:
        data = log.get("data", "").removeprefix("0x")
        if len(data) < 8 * 64:
            continue
        log_token = "0x" + word(data, 0)[24:].lower()
        if log_token != token_lower:
            continue
        topic0 = log["topics"][0].lower()
        is_sell = topic0 == TOPIC_SALE.lower()
        tf_raw = word_int(data, 7)
        tr_raw = word_int(data, 6)
        if is_bnb:
            funds_bnb = tf_raw / 1e18
        else:
            funds_bnb = (tf_raw / 1e18) / BNB_PRICE_USD
        events.append({
            "block":    int(log.get("blockNumber", "0x0"), 16),
            "tx":       log.get("transactionHash", ""),
            "is_sell":  is_sell,
            "tf_raw":   tf_raw,
            "tr_raw":   tr_raw,
            "funds_bnb": funds_bnb,
            "log_index": int(log.get("logIndex", "0x0"), 16),
        })
    events.sort(key=lambda e: (e["block"], e["log_index"]))
    return events


def analyze_token(t: dict):
    addr  = t["addr"]
    fb    = t["from_block"]
    tb    = t["to_block"]
    note  = t["note"]
    gmgn  = t.get("gmgn", {})

    print(f"\n{'='*72}")
    print(f"TOKEN: {addr}")
    print(f"  {note}")
    print(f"  Block range: {fb} – {tb}")
    if gmgn:
        print(f"  GMGN ground truth: {gmgn}")
    print(f"{'='*72}")

    # ── Step 1: getTokenInfo at "latest" for basic metadata ──────────────────
    print("\n[1] getTokenInfo at 'latest' (basic metadata):")
    try:
        info_latest = get_token_info_at(addr, "latest")
    except Exception as e:
        print(f"  ERROR: {e}")
        return

    if "error" in info_latest:
        print(f"  DECODE ERROR: {info_latest['error']}")
        return

    q_str = "BNB" if info_latest["quote_is_bnb"] else f"USD1 ({info_latest['quote_addr']})"
    print(f"  quote:          {q_str}")
    print(f"  lastPrice_raw:  {info_latest['last_price_raw']}")
    print(f"  mcap_bnb (now): {info_latest['mcap_bnb']:.4f} BNB  (${info_latest['mcap_bnb']*BNB_PRICE_USD:.0f})")
    if "max_funds_bnb" in info_latest:
        print(f"  max_funds:      {info_latest['max_funds_bnb']:.4f} BNB (grad cap)")
        print(f"  status:         {info_latest.get('status')} (2=graduated)")

    is_bnb = info_latest["quote_is_bnb"]

    # ── Step 2: fetch all trade events ───────────────────────────────────────
    print(f"\n[2] Fetching trade events {fb}–{tb}...")
    try:
        logs  = fetch_logs_chunked(fb, tb)
        evts  = parse_events(logs, addr, is_bnb)
    except Exception as e:
        print(f"  ERROR: {e}")
        return

    total_in_range = len(logs)
    print(f"  {len(evts)} events for this token (out of {total_in_range} total in range)")

    if not evts:
        print("  No events found — cannot compute entry/peak mcap")
        # Still try getTokenInfo at from_block
        print(f"\n[3] getTokenInfo at from_block={fb} (no events, checking creation state):")
        try:
            info_create = get_token_info_at(addr, fb)
            if "error" not in info_create:
                print(f"  lastPrice_raw at {fb}: {info_create['last_price_raw']}")
                print(f"  mcap_bnb:               {info_create['mcap_bnb']:.4f} BNB")
        except Exception as e:
            print(f"  ERROR: {e}")
        return

    buy_evts  = [e for e in evts if not e["is_sell"]]
    sell_evts = [e for e in evts if e["is_sell"]]
    print(f"  BUY events: {len(buy_evts)}, SELL events: {len(sell_evts)}")

    # ── Step 3: getTokenInfo at key blocks ───────────────────────────────────
    print(f"\n[3] getTokenInfo at KEY BLOCKS to get lastPrice_raw:")

    # creation block = from_block (earliest estimate)
    key_blocks = {"creation": fb}

    if buy_evts:
        key_blocks["first_buy"]    = buy_evts[0]["block"]
        # peak by funds_bnb
        peak_evt = max(buy_evts, key=lambda e: e["funds_bnb"])
        key_blocks["peak_funds"]   = peak_evt["block"]
        key_blocks["last_buy"]     = buy_evts[-1]["block"]

    if sell_evts:
        key_blocks["first_sell"]   = sell_evts[0]["block"]
        min_evt = min(evts, key=lambda e: e["funds_bnb"])
        key_blocks["min_funds"]    = min_evt["block"]

    results = {}
    for label, blk in key_blocks.items():
        try:
            info = get_token_info_at(addr, blk)
            if "error" in info:
                print(f"  {label} @ block {blk}: ERROR {info['error']}")
            else:
                results[label] = info
                mcap = info["mcap_bnb"]
                lpr  = info["last_price_raw"]
                gmgn_ref = ""
                if label == "creation" and "initial" in gmgn:
                    gmgn_ref = f"  ← GMGN initial: {gmgn['initial']:.3f} BNB"
                elif label == "first_buy" and "entry" in gmgn:
                    gmgn_ref = f"  ← GMGN entry:   {gmgn['entry']:.3f} BNB"
                elif label == "peak_funds" and "ath" in gmgn:
                    gmgn_ref = f"  ← GMGN ATH:     {gmgn['ath']:.3f} BNB"
                elif label == "min_funds" and "low" in gmgn:
                    gmgn_ref = f"  ← GMGN low:     {gmgn['low']:.3f} BNB"
                print(f"  {label:15} @ block {blk:10}: lastPrice_raw={lpr:>20}  mcap={mcap:9.4f} BNB{gmgn_ref}")
            time.sleep(0.2)
        except Exception as e:
            print(f"  {label} @ block {blk}: EXCEPTION {e}")

    # ── Step 4: Raw event table ───────────────────────────────────────────────
    print(f"\n[4] Raw event table (funds_bnb from event data):")
    print(f"  {'#':<4} {'Block':<12} {'Type':<5} {'funds_bnb':>12}  tx")
    print(f"  {'-'*72}")
    for i, e in enumerate(evts[:30]):
        t_str = "SELL" if e["is_sell"] else "BUY "
        print(f"  {i:<4} {e['block']:<12} {t_str} {e['funds_bnb']:>12.6f}  {e['tx'][:20]}...")
    if len(evts) > 30:
        print(f"  ... ({len(evts)-30} more events)")

    # ── Step 5: Reconciliation ────────────────────────────────────────────────
    if results and gmgn:
        print(f"\n[5] RECONCILIATION vs GMGN:")
        for label, info in results.items():
            mcap = info["mcap_bnb"]
            if label == "creation" and "initial" in gmgn:
                diff = mcap - gmgn["initial"]
                print(f"  initial:  got {mcap:.4f} BNB, GMGN {gmgn['initial']:.3f} BNB, diff {diff:+.4f} BNB ({diff/gmgn['initial']*100:+.1f}%)")
            elif label == "first_buy" and "entry" in gmgn:
                diff = mcap - gmgn["entry"]
                print(f"  entry:    got {mcap:.4f} BNB, GMGN {gmgn['entry']:.3f} BNB, diff {diff:+.4f} BNB ({diff/gmgn['entry']*100:+.1f}%)")
            elif label == "peak_funds" and "ath" in gmgn:
                diff = mcap - gmgn["ath"]
                print(f"  ATH:      got {mcap:.4f} BNB, GMGN {gmgn['ath']:.3f} BNB, diff {diff:+.4f} BNB ({diff/gmgn['ath']*100:+.1f}%)")
            elif label == "min_funds" and "low" in gmgn:
                diff = mcap - gmgn["low"]
                print(f"  low:      got {mcap:.4f} BNB, GMGN {gmgn['low']:.3f} BNB, diff {diff:+.4f} BNB ({diff/gmgn['low']*100:+.1f}%)")


def main():
    print(f"Testing formula: mcap_bnb = lastPrice_raw / 1e9  (kol_monitor.cpp approach)")
    print(f"BNB_PRICE_USD assumption: ${BNB_PRICE_USD}")
    print(f"TOKEN_MANAGER_HELPER3: {TOKEN_MANAGER_HELPER3}")
    for t in TOKENS:
        try:
            analyze_token(t)
        except Exception as e:
            print(f"\nFATAL for {t['addr']}: {e}")
            import traceback
            traceback.print_exc()
        time.sleep(0.3)
    print("\n\nDone.")


if __name__ == "__main__":
    main()
