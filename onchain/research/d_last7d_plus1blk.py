#!/usr/bin/env python3
"""
d_last7d_plus1blk.py — last-7-days D copy-trade at +1 block, via QuickNode.

QN free plan eth_getLogs is hard-capped at 5-block ranges, so a bulk scan
of 7 days (1.34M blocks) would need 268k calls. Instead:

  1. Moralis (one-call wallet history): get D's tx list for last 7 days.
     Filter txs to four.meme-bonding-curve contracts.
  2. QN eth_getTransactionReceipt: per-tx, no block-range limit.
     Parse the PROXY_MANAGER PURCHASE log → token, qi_bnb, tokens_out.
  3. Filter qi_bnb >= 0.625 ($400).
  4. QN eth_getLogs in 5-block chunks for the token's event window
     (entry_block .. entry_block + 200): ~40 QN calls per qualifying buy.
  5. Simulate +1 block entry, TP=+200% / SL=-3%, skip first 10 blocks.
  6. Output per-trade CSV + summary.

All chain reads except the wallet-history lookup go through QuickNode.
"""
import json, csv, sys, time, urllib.request, urllib.error, urllib.parse
from pathlib import Path
from collections import defaultdict
from datetime import timezone, timedelta, datetime

D = "0x2ce9d43d1cba6ae31d7f07bfe0098dfa2d833373"
PROXY_MANAGER = "0x5c952063c7fc8610ffdb798152d69f0b9550762b"
TOPIC_PURCHASE = "0x7db52723a3b2cdd6164364b3b766e65e540d7be48ffa89582956d8eaebe62942"
TOPIC_SALE     = "0x0a5575b3648bae2210cee56bf33254cc1ddfbc7bf637c0af2ac18b14fb1bae19"

BNB_USD       = 640.0
SIZE_BNB      = 0.03
FEE_PER_SIDE  = 0.01
GAS_BNB       = 0.00056
TOTAL_SUPPLY  = 1_000_000_000
MIN_KOL_BNB   = 0.625
TP_PCT        = 2.00
SL_PCT        = 0.03
SKIP_BLOCKS   = 0    # was 10. A real SL order fires the instant price crosses
                     # the threshold — there is no grace window in a real exchange.
                     # The 10-block grace made the prior backtest unfair to SL.
MAX_HOLD_BLK  = 200

OUT_CSV = Path("/home/kyi/LuminaV2/onchain/research/2026-05-13_d_last7d_plus1blk.csv")
OUT_MD  = Path("/home/kyi/LuminaV2/onchain/research/2026-05-13_d_last7d_plus1blk.md")


def load_env():
    env = {}
    p = Path("/home/kyi/LuminaV2/onchain/launchpad-snipe/.env")
    if p.exists():
        for line in p.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line: continue
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip()
    return env


def rpc_call(url, method, params, timeout=30, retries=3):
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method,
                          "params": params}).encode()
    headers = {"Content-Type": "application/json"}
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, data=payload, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read())
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            if attempt == retries - 1:
                raise
            time.sleep(2 ** attempt)


def moralis_get(env, path, params=None):
    key = env["MORALIS_API_KEY"]
    qs = ""
    if params:
        # Moralis' WAF rejects URL-encoded colons; pass timestamps raw.
        parts = []
        for k, v in params.items():
            parts.append(f"{k}={v}")
        qs = "?" + "&".join(parts)
    url = f"https://deep-index.moralis.io/api/v2.2{path}{qs}"
    req = urllib.request.Request(url, headers={
        "accept": "application/json",
        "X-API-Key": key,
        # Default Python-urllib UA is sometimes blocked by Moralis' Cloudflare.
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) curl/8.0",
    })
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def mcap(qi_wei, to_amt):
    if not to_amt or to_amt == 0: return 0
    return (float(qi_wei) / float(to_amt)) * TOTAL_SUPPLY * BNB_USD


def slip(size_bnb, mcap_usd):
    if mcap_usd <= 0: return 0.5
    return min(0.5, size_bnb / (mcap_usd / BNB_USD))


def pnl_copy(em, ex):
    if em <= 0 or ex <= 0: return 0.0
    si = slip(SIZE_BNB, em); so = slip(SIZE_BNB, ex)
    g = ex / em
    net = g * (1 - FEE_PER_SIDE - si) * (1 - FEE_PER_SIDE - so)
    return (SIZE_BNB * net - SIZE_BNB - GAS_BNB) * BNB_USD


def parse_log(log):
    data = (log["data"] or "").removeprefix("0x")
    if len(data) < 8 * 64:
        return None
    def w(i): return data[i*64:(i+1)*64]
    return {
        "block":      int(log["blockNumber"], 16),
        "log_index":  int(log.get("logIndex", "0x0"), 16),
        "tx_hash":    log["transactionHash"],
        "token":      "0x" + w(0)[24:].lower(),
        "actor":      "0x" + w(1)[24:].lower(),
        "is_buy":     log["topics"][0].lower() == TOPIC_PURCHASE.lower(),
        "tokens_out": int(w(3), 16),
        "quote_in":   int(w(4), 16),
    }


def main():
    env = load_env()
    qn_url = env["QUICKNODE_BSC_RPC_URL"]
    print(f"QN URL: {qn_url[:55]}…")

    # Current block via QN
    current = int(rpc_call(qn_url, "eth_blockNumber", [])["result"], 16)
    blocks_per_7d = int(7 * 86400 / 0.45)
    start_blk = current - blocks_per_7d
    print(f"Current block: {current:,}")
    print(f"7-day window:  {start_blk:,} → {current:,}")

    # Step 1: Moralis — D's wallet history for last 7 days
    print(f"\n[1/5] Moralis: pulling D's tx history for last 7 days…")
    # Use from_block instead of from_date — simpler, no timezone weirdness
    all_txs = []
    cursor = None
    pages = 0
    while True:
        params = {"chain": "bsc", "order": "DESC", "limit": 100,
                  "from_block": start_blk}
        if cursor: params["cursor"] = cursor
        r = moralis_get(env, f"/wallets/{D}/history", params)
        txs = r.get("result", [])
        all_txs.extend(txs)
        cursor = r.get("cursor")
        pages += 1
        print(f"  page {pages}: {len(txs)} txs (total {len(all_txs)})")
        if not cursor or not txs:
            break
        if pages >= 20:  # safety cap
            break
    print(f"  Total D txs in 7d: {len(all_txs)}")

    # Filter to D's outgoing txs (where from=D, value or input != empty)
    # We want txs that interact with four.meme via various helper contracts.
    # Strategy: keep any tx where input has 4d819a2a (buy selector) or its sell counterpart;
    #           or to_address contains 'fourmeme'-known helpers; or value > 0.625 BNB.
    candidate_txs = []
    for tx in all_txs:
        if (tx.get("from_address") or "").lower() != D:
            continue
        candidate_txs.append({
            "hash": tx["hash"],
            "block": int(tx["block_number"]),
            "to": (tx.get("to_address") or "").lower(),
            "value_bnb": float(tx.get("value", "0")) / 1e18,
            "input_prefix": (tx.get("input") or "")[:10].lower(),
        })
    print(f"  D outgoing txs: {len(candidate_txs)}")

    # Step 2: QN eth_getTransactionReceipt for each — find PURCHASE event with qi>=$400
    print(f"\n[2/5] QN: fetching receipts to find PURCHASE events ≥ $400…")
    qualifying_buys = []
    skipped_no_purchase = 0
    skipped_low_value = 0
    for i, tx in enumerate(candidate_txs):
        try:
            r = rpc_call(qn_url, "eth_getTransactionReceipt", [tx["hash"]], timeout=15)
            receipt = r.get("result")
        except Exception as e:
            print(f"  receipt fail {tx['hash'][:14]}: {e}")
            continue
        if not receipt:
            continue
        # Look for PROXY_MANAGER PURCHASE log with D as actor
        purchase_log = None
        for log in receipt.get("logs", []):
            if (log.get("address") or "").lower() != PROXY_MANAGER:
                continue
            topics = log.get("topics", [])
            if not topics or topics[0].lower() != TOPIC_PURCHASE.lower():
                continue
            ev = parse_log(log)
            if not ev:
                continue
            if ev["actor"] != D:
                continue
            purchase_log = ev
            break
        if not purchase_log:
            skipped_no_purchase += 1
            continue
        qi_bnb = purchase_log["quote_in"] / 1e18
        if qi_bnb < MIN_KOL_BNB:
            skipped_low_value += 1
            continue
        qualifying_buys.append({**purchase_log, "qi_bnb": qi_bnb})
        if (i + 1) % 25 == 0:
            print(f"  scanned {i+1}/{len(candidate_txs)} receipts; "
                  f"qualifying so far: {len(qualifying_buys)}")
        time.sleep(0.04)  # ~25 req/sec, gentle on QN

    print(f"  receipts scanned: {len(candidate_txs)}")
    print(f"  no PURCHASE event: {skipped_no_purchase}")
    print(f"  qi < $400: {skipped_low_value}")
    print(f"  qualifying D buys ≥ $400: {len(qualifying_buys)}")

    if not qualifying_buys:
        print("\nNo qualifying buys — exiting.")
        return

    # Step 3: QN eth_getLogs for each buy's 200-block post window (5-block chunks)
    print(f"\n[3/5] QN: pulling 200-block post-entry windows (5-block chunks)…")
    BUY_WINDOW = 200
    CHUNK = 5
    records = []
    for i, buy in enumerate(qualifying_buys):
        token = buy["token"]
        start = buy["block"]
        end = start + BUY_WINDOW
        token_events = []
        for chunk_start in range(start, end + 1, CHUNK):
            chunk_end = min(chunk_start + CHUNK - 1, end)
            try:
                r = rpc_call(qn_url, "eth_getLogs", [{
                    "address": PROXY_MANAGER,
                    "topics":  [[TOPIC_PURCHASE, TOPIC_SALE]],
                    "fromBlock": hex(chunk_start), "toBlock": hex(chunk_end),
                }], timeout=15)
                logs = r.get("result", []) if "error" not in r else []
            except Exception as e:
                print(f"    getLogs fail {buy['tx_hash'][:14]} chunk {chunk_start}-{chunk_end}: {e}")
                logs = []
            for log in logs:
                ev = parse_log(log)
                if ev and ev["token"] == token:
                    token_events.append(ev)
            time.sleep(0.04)

        token_events.sort(key=lambda e: (e["block"], e["log_index"]))

        # Step 4: simulate +1 block entry + TP/SL exit
        # +1 block = first event with block > buy.block
        plus1 = next((e for e in token_events if e["block"] > buy["block"]), None)
        if not plus1:
            records.append({**buy, "skip_reason": "no_plus1_event",
                            "entry_plus1_mcap": 0, "exit_mcap": 0,
                            "peak_mcap": 0, "exit_reason": "no_entry", "pnl_usd": 0})
            continue
        entry_block = plus1["block"]
        entry_mcap = mcap(plus1["quote_in"], plus1["tokens_out"])
        if entry_mcap <= 0:
            records.append({**buy, "skip_reason": "bad_em",
                            "entry_plus1_mcap": 0, "exit_mcap": 0,
                            "peak_mcap": 0, "exit_reason": "bad_entry", "pnl_usd": 0})
            continue
        d_entry_mcap = mcap(buy["quote_in"], buy["tokens_out"])

        sl_thresh = entry_mcap * (1 - SL_PCT)
        tp_thresh = entry_mcap * (1 + TP_PCT)
        last_mcap = entry_mcap
        peak_mcap = entry_mcap
        exit_mcap = None
        exit_reason = "end"
        for e in token_events:
            if e["block"] <= entry_block:
                continue
            offset = e["block"] - entry_block
            m = mcap(e["quote_in"], e["tokens_out"])
            if m <= 0: continue
            if m > entry_mcap * 50 and e["quote_in"] < 1e15: continue
            last_mcap = m
            if m > peak_mcap: peak_mcap = m
            if offset > MAX_HOLD_BLK:
                exit_mcap = m; exit_reason = "timeout"; break
            if offset < SKIP_BLOCKS:
                continue
            if m <= sl_thresh:
                exit_mcap = m; exit_reason = "sl"; break
            if m >= tp_thresh:
                exit_mcap = tp_thresh; exit_reason = "tp"; break
        if exit_mcap is None:
            exit_mcap = last_mcap; exit_reason = "end_of_data"

        pnl = pnl_copy(entry_mcap, exit_mcap)
        slip_pct = (entry_mcap / d_entry_mcap - 1) * 100 if d_entry_mcap > 0 else 0

        records.append({
            "block":            buy["block"],
            "tx_hash":          buy["tx_hash"],
            "token":            token,
            "d_qi_bnb":         round(buy["qi_bnb"], 4),
            "d_qi_usd":         round(buy["qi_bnb"] * BNB_USD, 2),
            "d_entry_mcap":     round(d_entry_mcap, 2),
            "entry_plus1_mcap": round(entry_mcap, 2),
            "plus1_slip_pct":   round(slip_pct, 2),
            "peak_mcap":        round(peak_mcap, 2),
            "exit_mcap":        round(exit_mcap, 2),
            "exit_reason":      exit_reason,
            "pnl_usd":          round(pnl, 2),
        })
        if (i + 1) % 5 == 0 or i + 1 == len(qualifying_buys):
            tot = sum(r.get("pnl_usd", 0) for r in records)
            print(f"  {i+1}/{len(qualifying_buys)}  cumulative PnL: ${tot:+.2f}",
                  flush=True)

    # Step 5: write CSV + markdown
    print(f"\n[5/5] Writing output…")
    records.sort(key=lambda r: r["block"])
    fields = ["row","block","tx_hash","token","d_qi_bnb","d_qi_usd","d_entry_mcap",
              "entry_plus1_mcap","plus1_slip_pct","peak_mcap","exit_mcap",
              "exit_reason","pnl_usd"]
    with open(OUT_CSV, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for i, r in enumerate(records, 1):
            r["row"] = i
            w.writerow(r)

    n = len(records)
    pnl_total = sum(r.get("pnl_usd", 0) for r in records)
    wins = sum(1 for r in records if r.get("pnl_usd", 0) > 0)
    by_reason = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    for r in records:
        s = by_reason[r.get("exit_reason", "?")]
        s["n"] += 1; s["pnl"] += r.get("pnl_usd", 0)

    md = ["# D last-7-days +1 block copy (QN-sourced, 2026-05-13)\n"]
    md.append(f"Window: block {start_blk:,} → {current:,} (~7 days, "
              f"ending {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')})\n")
    md.append(f"Setup:")
    md.append(f"- D's outgoing txs sourced via Moralis history (one call)")
    md.append(f"- Per-tx receipts + per-token event windows via QN")
    md.append(f"- Filter: D BUY with quote_in ≥ {MIN_KOL_BNB} BNB (~${MIN_KOL_BNB*BNB_USD:.0f})")
    md.append(f"- Copy at +1 block, {SIZE_BNB} BNB, 1% fee/side + slip + 1 gwei gas")
    md.append(f"- Exit: skip {SKIP_BLOCKS} blocks, TP=+{int(TP_PCT*100)}% / "
              f"SL=−{int(SL_PCT*100)}%, max {MAX_HOLD_BLK} blocks (~90s)\n")
    md.append(f"## Headline\n")
    md.append(f"- **D buys ≥ $400 in last 7 days: {n}**")
    md.append(f"- **Total PnL: ${pnl_total:+,.2f}**")
    md.append(f"- **$/trade: ${pnl_total/max(1,n):+.2f}**")
    md.append(f"- **Win rate: {100*wins/max(1,n):.1f}%** ({wins}W / {n-wins}L)")
    md.append(f"- **$/day: ${pnl_total/7:+.2f}**\n")
    md.append("## Exit-reason breakdown\n")
    md.append("| Reason | Trades | $/trade | Total |")
    md.append("|---|---|---|---|")
    for reason in sorted(by_reason.keys(), key=lambda k: -by_reason[k]["pnl"]):
        s = by_reason[reason]
        md.append(f"| {reason} | {s['n']} | ${s['pnl']/max(1,s['n']):+.2f} | "
                  f"${s['pnl']:+,.0f} |")
    md.append("\n## All trades (sorted by block)\n")
    md.append("| # | block | token | D qi$ | D mcap | +1blk mcap | slip% | peak | exit | reason | PnL |")
    md.append("|---|---|---|---|---|---|---|---|---|---|---|")
    for i, r in enumerate(records, 1):
        md.append(f"| {i} | {r['block']:,} | `{r['token'][:12]}…` | "
                  f"${r.get('d_qi_usd',0):,.0f} | ${r.get('d_entry_mcap',0):,.0f} | "
                  f"${r.get('entry_plus1_mcap',0):,.0f} | "
                  f"{r.get('plus1_slip_pct',0):+.1f}% | "
                  f"${r.get('peak_mcap',0):,.0f} | ${r.get('exit_mcap',0):,.0f} | "
                  f"{r.get('exit_reason','?')} | **${r.get('pnl_usd',0):+.2f}** |")
    OUT_MD.write_text("\n".join(md))

    print(f"\nCSV: {OUT_CSV}")
    print(f"MD:  {OUT_MD}\n")
    print("=" * 75)
    print(f"  D buys ≥ $400 in last 7 days: {n}")
    print(f"  Total PnL @ +1blk, TP+200% / SL-3%: ${pnl_total:+,.2f}")
    print(f"  $/trade: ${pnl_total/max(1,n):+.2f}   win%: {100*wins/max(1,n):.1f}%")
    print(f"  $/day:   ${pnl_total/7:+.2f}   (at {SIZE_BNB} BNB)")
    print("=" * 75)


if __name__ == "__main__":
    main()
