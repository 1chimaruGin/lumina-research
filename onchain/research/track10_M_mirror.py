#!/usr/bin/env python3
"""
track10_M_mirror.py — fresh "this month" M-only backtest.
  +1 block entry after M's BUY, +1 block exit after M's SELL on same token.

Filter:  M buy ≥ $400 quote-aware (USD1 fix applied via heuristic).
Sizing:  reports BOTH fixed 0.03 BNB and 5% proportional (capped 0.3 BNB).
Sources: Moralis (M's tx history) → QN (receipts + token event windows).

Fallback: if M doesn't sell within MAX_HOLD_BLK, exit at last-seen mcap.
"""
import json, csv, sys, time, urllib.request, urllib.parse
from pathlib import Path
from collections import defaultdict
from datetime import datetime, timezone, timedelta

M_WALLET = "0xc2c6acd377458010713e733e1b21dd6f670d091c"
PROXY_MANAGER = "0x5c952063c7fc8610ffdb798152d69f0b9550762b"
TOPIC_PURCHASE = "0x7db52723a3b2cdd6164364b3b766e65e540d7be48ffa89582956d8eaebe62942"
TOPIC_SALE     = "0x0a5575b3648bae2210cee56bf33254cc1ddfbc7bf637c0af2ac18b14fb1bae19"

BNB_USD = 640.0
SIZE_BNB_FIXED = 0.03
SIZE_FRAC = 0.05
SIZE_CAP_BNB = 0.30
FEE_PER_SIDE = 0.01
GAS_BNB = 0.00056
TOTAL_SUPPLY = 1_000_000_000
MIN_BUY_USD = 400.0
MAX_HOLD_BLK = 1000
DAYS = 30

OUT_MD  = Path("/home/kyi/LuminaV2/onchain/research/2026-05-21_M_mirror.md")
OUT_CSV = Path("/home/kyi/LuminaV2/onchain/research/2026-05-21_M_mirror.csv")


def load_env():
    env = {}
    for line in Path("/home/kyi/LuminaV2/onchain/launchpad-snipe/.env").read_text().splitlines():
        if line and not line.startswith("#") and "=" in line:
            k,v = line.split("=",1); env[k.strip()] = v.strip()
    return env


RPC_POOL = []   # filled in main() — primary first, then public fallbacks


def rpc(_unused_url, method, params, timeout=15, retries=4):
    body = json.dumps({"jsonrpc":"2.0","id":1,"method":method,"params":params}).encode()
    last_err = None
    for a in range(retries):
        for url in RPC_POOL:
            try:
                req = urllib.request.Request(url, data=body, headers={
                    "Content-Type":"application/json",
                    "User-Agent":"Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    res = json.loads(r.read())
                if "error" in res:
                    last_err = res["error"]; continue
                return res
            except Exception as e:
                last_err = e
                continue
        time.sleep(min(8, 2**a))
    raise RuntimeError(f"all RPCs failed: {last_err}")


def moralis_get(env, path, params=None, retries=5):
    parts = [f"{k}={v}" for k,v in (params or {}).items()]
    url = f"https://deep-index.moralis.io/api/v2.2{path}?" + "&".join(parts)
    last = None
    for a in range(retries):
        try:
            req = urllib.request.Request(url, headers={
                "accept":"application/json","X-API-Key": env["MORALIS_API_KEY"],
                "User-Agent":"Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read())
        except Exception as e:
            last = e
            time.sleep(min(10, 1.5 * (a+1)))
    raise RuntimeError(f"moralis failed after {retries} retries: {last}")


def parse_log(log):
    data = (log.get("data") or "").removeprefix("0x")
    if len(data) < 8*64: return None
    def w(i): return data[i*64:(i+1)*64]
    return {
        "block": int(log["blockNumber"],16),
        "log_index": int(log.get("logIndex","0x0"),16),
        "tx_hash": log["transactionHash"],
        "token": "0x"+w(0)[24:].lower(),
        "actor": "0x"+w(1)[24:].lower(),
        "is_buy": log["topics"][0].lower() == TOPIC_PURCHASE.lower(),
        "tokens_out": int(w(3),16),
        "quote_in": int(w(4),16),
    }


def mcap(qi, to, is_bnb):
    if not to or to == 0: return 0
    q = (float(qi)/float(to)) * TOTAL_SUPPLY
    return q * BNB_USD if is_bnb else q


def detect_is_bnb(qi, to):
    if not to or to == 0: return True
    return (float(qi)/float(to)) * TOTAL_SUPPLY * BNB_USD < 500_000


def slip(s, m):
    if m <= 0: return 0.5
    return min(0.5, s/(m/BNB_USD))


def pnl_size(em, ex, size_bnb):
    if em <= 0 or ex <= 0 or size_bnb <= 0: return 0.0
    si, so = slip(size_bnb, em), slip(size_bnb, ex)
    g = ex/em
    net = g*(1-FEE_PER_SIDE-si)*(1-FEE_PER_SIDE-so)
    return (size_bnb*net - size_bnb - GAS_BNB) * BNB_USD


def main():
    env = load_env()
    global RPC_POOL
    RPC_POOL = [
        env.get("QUICKNODE_BSC_RPC_URL",""),
        "https://bsc-rpc.publicnode.com",
        "https://bsc-dataseed.binance.org/",
        "https://1rpc.io/bnb",
    ]
    RPC_POOL = [u for u in RPC_POOL if u]
    qn = RPC_POOL[0]
    current = int(rpc(qn,"eth_blockNumber",[])["result"],16)
    start_blk = current - int(DAYS * 86400 / 0.45)
    print(f"Window: {start_blk:,} → {current:,} (~{DAYS} days, BSC) — M = {M_WALLET[:14]}…")

    # 1. Moralis: M's tx history in window
    print(f"[1/4] Moralis: M tx history…")
    txs, cursor, pages = [], None, 0
    while True:
        params = {"chain":"bsc","order":"DESC","limit":100,"from_block":start_blk}
        if cursor: params["cursor"] = cursor
        r = moralis_get(env, f"/wallets/{M_WALLET}/history", params)
        page = r.get("result", [])
        txs.extend(page)
        cursor = r.get("cursor"); pages += 1
        if not cursor or not page or pages >= 30: break
    out_txs = [t["hash"] for t in txs if (t.get("from_address") or "").lower() == M_WALLET]
    print(f"  {len(txs)} txs ({pages}p), {len(out_txs)} outgoing")

    # 2. QN: receipts → M's BUY and SELL events per token
    print("[2/4] QN: receipts → classify M's buys/sells per token…")
    by_token = defaultdict(lambda: {"buys": [], "sells": []})
    for i, h in enumerate(out_txs):
        try:
            r = rpc(qn, "eth_getTransactionReceipt", [h])
            rec = r.get("result")
        except Exception:
            continue
        if not rec: continue
        for log in rec.get("logs", []):
            if (log.get("address") or "").lower() != PROXY_MANAGER: continue
            topics = log.get("topics") or []
            if not topics: continue
            t0 = topics[0].lower()
            if t0 not in (TOPIC_PURCHASE.lower(), TOPIC_SALE.lower()): continue
            ev = parse_log(log)
            if not ev or ev["actor"] != M_WALLET: continue
            tok = ev["token"]
            if ev["is_buy"]:
                # quote-aware $400 filter
                is_bnb = detect_is_bnb(ev["quote_in"], ev["tokens_out"])
                raw = ev["quote_in"] / 1e18
                buy_usd = raw*BNB_USD if is_bnb else raw
                if buy_usd >= MIN_BUY_USD:
                    by_token[tok]["buys"].append({
                        "block": ev["block"], "qi": ev["quote_in"],
                        "to": ev["tokens_out"], "is_bnb": is_bnb,
                        "buy_usd": buy_usd,
                        "buy_bnb_eq": raw if is_bnb else raw/BNB_USD,
                    })
            else:
                by_token[tok]["sells"].append({
                    "block": ev["block"], "qi": ev["quote_in"],
                    "to": ev["tokens_out"],
                })
        if (i+1) % 50 == 0:
            print(f"  receipt {i+1}/{len(out_txs)}; tokens_so_far={len(by_token)}")
        time.sleep(0.03)
    n_buys = sum(len(d["buys"]) for d in by_token.values())
    n_sells = sum(len(d["sells"]) for d in by_token.values())
    print(f"  tokens={len(by_token)} M_buys≥$400={n_buys} M_sells={n_sells}")
    if n_buys == 0:
        print("No qualifying buys — exiting"); return

    # 3. Pull event windows in ONE call per token (publicnode/1rpc support large
    #    ranges; 5-block chunks via QN-only would take ~960 calls for 24 tokens
    #    and time out).
    print("[3/4] Pulling event windows (1 call per token, large range)…")
    events_by_tok = {}
    qualifying_tokens = [tok for tok, d in by_token.items() if d["buys"]]
    print(f"  {len(qualifying_tokens)} tokens to fetch")
    for j, tok in enumerate(qualifying_tokens):
        first_buy_blk = min(b["block"] for b in by_token[tok]["buys"])
        end = first_buy_blk + MAX_HOLD_BLK + 5
        evs = []
        try:
            r = rpc(qn, "eth_getLogs", [{
                "address": PROXY_MANAGER,
                "topics": [[TOPIC_PURCHASE, TOPIC_SALE]],
                "fromBlock": hex(first_buy_blk), "toBlock": hex(end)}])
            logs = r.get("result", []) if "error" not in r else []
        except Exception as e:
            print(f"  {tok[:12]}… getLogs ERR: {e}"); logs = []
        for log in logs:
            ev = parse_log(log)
            if ev and ev["token"] == tok:
                evs.append((ev["block"], ev["log_index"],
                             ev["quote_in"], ev["tokens_out"]))
        evs.sort()
        events_by_tok[tok] = evs
        if (j+1) % 5 == 0 or (j+1) == len(qualifying_tokens):
            print(f"  {j+1}/{len(qualifying_tokens)} tokens; "
                  f"evs_so_far={sum(len(v) for v in events_by_tok.values())}",
                  flush=True)

    # 4. Simulate +1 entry / +1 exit-on-M-sell
    print("[4/4] Simulating +1 entry / +1 M-sell exit…")
    records = []
    for tok, d in by_token.items():
        sells_sorted = sorted(d["sells"], key=lambda s: s["block"])
        evs = events_by_tok.get(tok, [])
        for buy in d["buys"]:
            # Entry: first event after buy block
            entry = next((e for e in evs if e[0] > buy["block"]), None)
            if not entry: continue
            eb = entry[0]
            em = mcap(entry[2], entry[3], buy["is_bnb"])
            if em <= 0: continue
            # Exit trigger: first M-sell with block > buy block; exit price = first event > sell_block
            m_sell = next((s for s in sells_sorted if s["block"] > buy["block"]), None)
            exit_mcap = None
            exit_reason = "no_sell_timeout"
            if m_sell:
                exit_ev = next((e for e in evs
                                if e[0] > m_sell["block"]
                                and e[0] - eb <= MAX_HOLD_BLK), None)
                if exit_ev:
                    exit_mcap = mcap(exit_ev[2], exit_ev[3], buy["is_bnb"])
                    exit_reason = "mirror_sell+1"
            if exit_mcap is None or exit_mcap <= 0:
                # timeout: last event within window
                last = None
                for blk, _, qi, toa in evs:
                    if blk <= eb: continue
                    if blk - eb > MAX_HOLD_BLK: break
                    last = (qi, toa)
                if last:
                    exit_mcap = mcap(last[0], last[1], buy["is_bnb"])
                    exit_reason = "timeout_last_mcap"
                else:
                    continue

            # PnL fixed and proportional
            pnl_fix = pnl_size(em, exit_mcap, SIZE_BNB_FIXED)
            size_prop = min(SIZE_CAP_BNB, SIZE_FRAC * buy["buy_bnb_eq"])
            pnl_prop = pnl_size(em, exit_mcap, size_prop)
            records.append({
                "buy_block": buy["block"], "token": tok,
                "is_bnb": int(buy["is_bnb"]),
                "buy_usd": round(buy["buy_usd"], 2),
                "buy_bnb_eq": round(buy["buy_bnb_eq"], 4),
                "entry_mcap": round(em, 2),
                "exit_mcap": round(exit_mcap, 2),
                "exit_reason": exit_reason,
                "size_fixed_bnb": SIZE_BNB_FIXED,
                "pnl_fixed_usd": round(pnl_fix, 2),
                "size_prop_bnb": round(size_prop, 4),
                "pnl_prop_usd": round(pnl_prop, 2),
            })

    records.sort(key=lambda r: r["buy_block"])
    n = len(records)
    if n == 0:
        print("No simulatable trades"); return
    blocks = [r["buy_block"] for r in records]
    span_days = max(1, int((max(blocks)-min(blocks))*0.45/86400))

    # CSV
    with open(OUT_CSV, "w", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=list(records[0].keys()))
        wr.writeheader(); wr.writerows(records)

    # Aggregate fixed vs prop
    def agg(key):
        tot = sum(r[key] for r in records)
        wins = sum(1 for r in records if r[key] > 0)
        return tot, wins
    tot_fix, w_fix = agg("pnl_fixed_usd")
    tot_prop, w_prop = agg("pnl_prop_usd")
    reasons = defaultdict(int)
    for r in records: reasons[r["exit_reason"]] += 1

    md = [f"# Track 10: M-only mirror exit — {DAYS}-day fresh window (2026-05-21)\n"]
    md.append(f"Strategy: enter +1 block after M's BUY ≥ ${MIN_BUY_USD:.0f} (quote-aware), ")
    md.append(f"exit +1 block after M's SELL (or timeout at {MAX_HOLD_BLK} blocks).\n")
    md.append(f"Window: ~{DAYS} days, block-span ≈ {span_days}d.")
    md.append(f"Sample: **{n} simulatable copy trades**.\n")
    md.append("## Exit-reason breakdown\n")
    md.append("| Reason | Trades |")
    md.append("|---|---|")
    for k, v in sorted(reasons.items(), key=lambda x: -x[1]):
        md.append(f"| {k} | {v} |")
    md.append("")
    md.append("## Results — fixed 0.03 BNB sizing\n")
    md.append(f"- Total PnL: **${tot_fix:+,.2f}**")
    md.append(f"- $/trade: ${tot_fix/n:+.2f}")
    md.append(f"- Win rate: {100*w_fix/n:.1f}% ({w_fix}W / {n-w_fix}L)")
    md.append(f"- $/day: **${tot_fix/span_days:+.2f}** at 0.03 BNB\n")
    md.append("## Results — 5% proportional (cap 0.3 BNB)\n")
    md.append(f"- Total PnL: **${tot_prop:+,.2f}**")
    md.append(f"- $/trade: ${tot_prop/n:+.2f}")
    md.append(f"- Win rate: {100*w_prop/n:.1f}%")
    md.append(f"- $/day: **${tot_prop/span_days:+.2f}**\n")
    md.append("## Notes\n")
    md.append("- USD1 fix applied via live-style heuristic (BNB-formula mcap ≥ $500k ⇒ USD1).")
    md.append("- Pure mirror-exit: no adaptive trail, no fixed TP/SL. Exit follows M's sell timing.")
    md.append("- Compare to PORTFOLIO_KOPY M-only adaptive trail: $10/$31 backtest range; this is a different exit policy entirely.")
    OUT_MD.write_text("\n".join(md))

    print(f"\nMD:  {OUT_MD}")
    print(f"CSV: {OUT_CSV}\n")
    print("=" * 60)
    print(f"  M-mirror trades: {n}  over ≈{span_days} days")
    print(f"  fixed 0.03 BNB: total=${tot_fix:+,.2f}  $/trade=${tot_fix/n:+.2f}  "
          f"win={100*w_fix/n:.1f}%  $/day=${tot_fix/span_days:+.2f}")
    print(f"  5% prop (cap 0.3): total=${tot_prop:+,.2f}  $/trade=${tot_prop/n:+.2f}  "
          f"win={100*w_prop/n:.1f}%  $/day=${tot_prop/span_days:+.2f}")
    print(f"  exit reasons: {dict(reasons)}")
    print("=" * 60)


if __name__ == "__main__":
    main()
