#!/usr/bin/env python3
"""
d_last7d_grid.py — full TP/SL grid on the last-7-days D buys (no skip window).

Step 1: pull D's qualifying buys + each token's event window (cached to JSON).
Step 2: grid-search across TP/SL combos.
Step 3: output matrix + per-cell best.
"""
import json, csv, sys, time, urllib.request, urllib.parse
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
MAX_HOLD_BLK  = 200

# Grid — extended to low-TP region for high-win-rate configs
SL_GRID = [0.05, 0.10, 0.15, 0.20, 0.30, 0.50, 0.70, 0.99]
TP_GRID = [0.05, 0.07, 0.10, 0.15, 0.20, 0.25, 0.30, 0.50, 0.75, 1.00, 2.00, 5.00]

# Window in days (default 7, overridable via --days N)
DAYS_DEFAULT = 7
if "--days" in sys.argv:
    DAYS_DEFAULT = int(sys.argv[sys.argv.index("--days") + 1])

CACHE = Path(f"/home/kyi/LuminaV2/onchain/research/2026-05-13_d_last{DAYS_DEFAULT}d_cache.json")
OUT_MD = Path(f"/home/kyi/LuminaV2/onchain/research/2026-05-13_d_last{DAYS_DEFAULT}d_grid.md")


def load_env():
    env = {}
    for line in Path("/home/kyi/LuminaV2/onchain/launchpad-snipe/.env").read_text().splitlines():
        if "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip()
    return env


def rpc(url, method, params, timeout=20, retries=3):
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, data=payload,
                                          headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read())
        except Exception:
            if attempt == retries - 1: raise
            time.sleep(2 ** attempt)


def moralis_get(env, path, params=None):
    parts = [f"{k}={v}" for k, v in (params or {}).items()]
    url = f"https://deep-index.moralis.io/api/v2.2{path}?" + "&".join(parts)
    req = urllib.request.Request(url, headers={
        "accept": "application/json",
        "X-API-Key": env["MORALIS_API_KEY"],
        "User-Agent": "Mozilla/5.0",
    })
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def parse_log(log):
    data = (log.get("data") or "").removeprefix("0x")
    if len(data) < 8 * 64: return None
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


def mcap(qi, to):
    if not to or to == 0: return 0
    return (float(qi) / float(to)) * TOTAL_SUPPLY * BNB_USD


def slip(s, m):
    if m <= 0: return 0.5
    return min(0.5, s / (m / BNB_USD))


def pnl_copy(em, ex):
    if em <= 0 or ex <= 0: return 0.0
    si, so = slip(SIZE_BNB, em), slip(SIZE_BNB, ex)
    g = ex / em
    net = g * (1 - FEE_PER_SIDE - si) * (1 - FEE_PER_SIDE - so)
    return (SIZE_BNB * net - SIZE_BNB - GAS_BNB) * BNB_USD


def pull_data(days=DAYS_DEFAULT):
    env = load_env()
    qn = env["QUICKNODE_BSC_RPC_URL"]
    current = int(rpc(qn, "eth_blockNumber", [])["result"], 16)
    start_blk = current - int(days * 86400 / 0.45)
    print(f"Window: {start_blk:,} → {current:,} ({days} days)")

    # 1. Moralis tx list — safety cap scales with days (assume max ~150 tx/day → 1.5 pages/day)
    page_cap = max(20, days * 2)
    txs, cursor, pages = [], None, 0
    while True:
        params = {"chain": "bsc", "order": "DESC", "limit": 100, "from_block": start_blk}
        if cursor: params["cursor"] = cursor
        r = moralis_get(env, f"/wallets/{D}/history", params)
        page = r.get("result", [])
        txs.extend(page)
        cursor = r.get("cursor")
        pages += 1
        if pages % 10 == 0:
            print(f"  Moralis page {pages}: total txs {len(txs)}", flush=True)
        if not cursor or not page or pages >= page_cap: break
    print(f"Moralis: {len(txs)} D txs in {days}d ({pages} pages)")

    out_txs = [t["hash"] for t in txs
               if (t.get("from_address") or "").lower() == D]
    print(f"D outgoing: {len(out_txs)}")

    # 2. Receipts: find PURCHASE ≥ $400
    qualifying = []
    for i, h in enumerate(out_txs):
        try:
            r = rpc(qn, "eth_getTransactionReceipt", [h], timeout=15)
            receipt = r.get("result")
        except Exception:
            continue
        if not receipt: continue
        for log in receipt.get("logs", []):
            if (log.get("address") or "").lower() != PROXY_MANAGER: continue
            topics = log.get("topics", [])
            if not topics or topics[0].lower() != TOPIC_PURCHASE.lower(): continue
            ev = parse_log(log)
            if not ev or ev["actor"] != D: continue
            qi_bnb = ev["quote_in"] / 1e18
            if qi_bnb >= MIN_KOL_BNB:
                qualifying.append({**ev, "qi_bnb": qi_bnb})
            break
        if (i+1) % 50 == 0:
            print(f"  receipt {i+1}/{len(out_txs)}  qualifying: {len(qualifying)}")
        time.sleep(0.03)
    print(f"Qualifying D buys ≥ $400: {len(qualifying)}")

    # 3. Pull post-entry event windows (5-block chunks via QN)
    data = []
    for i, buy in enumerate(qualifying):
        token = buy["token"]
        events = []
        start = buy["block"]
        end = start + MAX_HOLD_BLK + 5
        for s in range(start, end + 1, 5):
            e = min(s + 4, end)
            try:
                r = rpc(qn, "eth_getLogs", [{
                    "address": PROXY_MANAGER,
                    "topics":  [[TOPIC_PURCHASE, TOPIC_SALE]],
                    "fromBlock": hex(s), "toBlock": hex(e),
                }], timeout=15)
                logs = r.get("result", []) if "error" not in r else []
            except Exception:
                logs = []
            for log in logs:
                ev = parse_log(log)
                if ev and ev["token"] == token:
                    events.append({"block": ev["block"], "log_index": ev["log_index"],
                                   "is_buy": ev["is_buy"],
                                   "quote_in": ev["quote_in"],
                                   "tokens_out": ev["tokens_out"]})
            time.sleep(0.03)
        events.sort(key=lambda e: (e["block"], e["log_index"]))
        data.append({
            "tx_hash": buy["tx_hash"],
            "token": token,
            "d_block": buy["block"],
            "d_qi_bnb": buy["qi_bnb"],
            "events": events,
        })
        if (i+1) % 5 == 0:
            print(f"  events {i+1}/{len(qualifying)}", flush=True)

    CACHE.write_text(json.dumps(data))
    print(f"Cached to {CACHE}")
    return data


def simulate(events, entry_mcap, tp_pct, sl_pct):
    """No skip window — SL fires the instant price crosses threshold."""
    sl_thresh = entry_mcap * (1 - sl_pct)
    tp_thresh = entry_mcap * (1 + tp_pct)
    last = entry_mcap
    for e in events:
        m = mcap(e["quote_in"], e["tokens_out"])
        if m <= 0: continue
        if m > entry_mcap * 50 and e["quote_in"] < 1e15: continue
        last = m
        if m <= sl_thresh:
            return pnl_copy(entry_mcap, m), "sl"
        if m >= tp_thresh:
            return pnl_copy(entry_mcap, tp_thresh), "tp"
    return pnl_copy(entry_mcap, last), "end"


def main():
    if CACHE.exists() and "--repull" not in sys.argv:
        data = json.loads(CACHE.read_text())
        print(f"Loaded {len(data)} buys from cache: {CACHE}")
    else:
        data = pull_data()

    # Precompute entry_mcap per buy + event lists relative to entry
    trades = []
    for d in data:
        token, d_block = d["token"], d["d_block"]
        evs = d["events"]
        # +1 block entry: first event AFTER d_block
        plus1 = next((e for e in evs if e["block"] > d_block), None)
        if not plus1:
            continue
        entry_block = plus1["block"]
        em = mcap(plus1["quote_in"], plus1["tokens_out"])
        if em <= 0:
            continue
        post_entry = [e for e in evs if e["block"] > entry_block
                      and e["block"] - entry_block <= MAX_HOLD_BLK]
        trades.append({"entry_mcap": em, "events_after": post_entry, "d_qi": d["d_qi_bnb"]})
    print(f"Simulatable trades: {len(trades)}")

    # Grid
    rows = []
    for sl in SL_GRID:
        row = {"sl": sl}
        for tp in TP_GRID:
            total = 0.0
            wins = 0
            sl_hits = 0
            tp_hits = 0
            end_hits = 0
            for t in trades:
                pnl, reason = simulate(t["events_after"], t["entry_mcap"], tp, sl)
                total += pnl
                if pnl > 0: wins += 1
                if reason == "sl": sl_hits += 1
                elif reason == "tp": tp_hits += 1
                else: end_hits += 1
            n = len(trades)
            row[f"tp_{int(tp*100)}"] = {
                "n": n, "total": total, "per_trade": total/max(1,n),
                "win_pct": 100*wins/max(1,n),
                "sl": sl_hits, "tp": tp_hits, "end": end_hits,
            }
        rows.append(row)

    # Find best cell by $/trade AND best by win-rate (with $/trade > 0)
    best = None         # max $/trade overall
    best_winrate = None # max win-rate among positive-EV cells
    for r in rows:
        for k, v in r.items():
            if k == "sl": continue
            if not best or v["per_trade"] > best[2]["per_trade"]:
                best = (r["sl"], k, v)
            if v["per_trade"] > 0 and (
                not best_winrate or v["win_pct"] > best_winrate[2]["win_pct"]
            ):
                best_winrate = (r["sl"], k, v)
    sl_b, tp_key, best_cell = best
    tp_b = int(tp_key.split("_")[1]) / 100
    if best_winrate:
        sl_w, tp_key_w, best_wr_cell = best_winrate
        tp_w = int(tp_key_w.split("_")[1]) / 100

    # Render
    md = [f"# D last-{DAYS_DEFAULT}-days TP/SL grid (no skip window) — 2026-05-13\n"]
    md.append(f"Honest exit: SL fires the instant mcap ≤ entry × (1−SL_pct).\n")
    md.append(f"Sample: **{len(trades)} D buys ≥ $400 over last {DAYS_DEFAULT} days**\n")

    md.append("## $/trade matrix\n")
    md.append("Rows = SL, Cols = TP. **Bold** = highest in matrix.\n")
    cols = " | ".join(f"TP+{int(t*100):>4}%" for t in TP_GRID)
    md.append(f"|       | {cols} |")
    md.append("|" + "---|" * (len(TP_GRID) + 1))
    for r in rows:
        sl = r["sl"]
        cells = []
        for tp in TP_GRID:
            v = r[f"tp_{int(tp*100)}"]
            pt = v["per_trade"]
            mark = "**" if (sl == sl_b and f"tp_{int(tp*100)}" == tp_key) else ""
            cells.append(f"{mark}${pt:+.2f}{mark}")
        md.append(f"| SL −{int(sl*100):>2}% | " + " | ".join(cells) + " |")
    md.append("")

    md.append("## Win % matrix\n")
    md.append(f"|       | {cols} |")
    md.append("|" + "---|" * (len(TP_GRID) + 1))
    for r in rows:
        sl = r["sl"]
        cells = []
        for tp in TP_GRID:
            v = r[f"tp_{int(tp*100)}"]
            cells.append(f"{v['win_pct']:.0f}%")
        md.append(f"| SL −{int(sl*100):>2}% | " + " | ".join(cells) + " |")
    md.append("")

    md.append(f"## Best cells\n")
    md.append(f"### Max $/trade (EV-optimal)")
    md.append(f"**TP=+{int(tp_b*100)}%, SL=−{int(sl_b*100)}%** → "
              f"${best_cell['per_trade']:+.2f}/trade × {best_cell['n']} trades = "
              f"**${best_cell['total']:+,.2f}** ({best_cell['win_pct']:.1f}% win, "
              f"${best_cell['total']/DAYS_DEFAULT:+.2f}/day)")
    md.append(f"Exit dist: tp={best_cell['tp']} sl={best_cell['sl']} end={best_cell['end']}\n")
    if best_winrate:
        md.append(f"### Max WIN-RATE among positive-EV cells")
        md.append(f"**TP=+{int(tp_w*100)}%, SL=−{int(sl_w*100)}%** → "
                  f"${best_wr_cell['per_trade']:+.2f}/trade × {best_wr_cell['n']} = "
                  f"**${best_wr_cell['total']:+,.2f}** "
                  f"({best_wr_cell['win_pct']:.1f}% win, "
                  f"${best_wr_cell['total']/DAYS_DEFAULT:+.2f}/day)")
        md.append(f"Exit dist: tp={best_wr_cell['tp']} sl={best_wr_cell['sl']} end={best_wr_cell['end']}\n")

    md.append(f"## Why tight SL hurts\n")
    md.append(f"With SL=−3% the median entry slip alone (~+33% from D's mcap) ")
    md.append(f"means our +1 block fill is in the volatile zone. The bonding ")
    md.append(f"curve wobbles ±5-15% in the first few blocks for almost every ")
    md.append(f"token. A −3% SL fires on nearly every trade before the trend ")
    md.append(f"resolves. Wider SL gives the trade room to either run or fade ")
    md.append(f"to a smaller final loss.\n")

    OUT_MD.write_text("\n".join(md))
    print(f"\nWrote {OUT_MD}")

    print(f"\n=== {DAYS_DEFAULT}-day grid, {len(trades)} trades ===")
    print(f"  Max $/trade:  TP+{int(tp_b*100)}% × SL−{int(sl_b*100)}% → "
          f"${best_cell['per_trade']:+.2f}/trade, ${best_cell['total']:+,.2f} total, "
          f"${best_cell['total']/DAYS_DEFAULT:+.2f}/day ({best_cell['win_pct']:.1f}% win)")
    if best_winrate:
        print(f"  Max WIN%:     TP+{int(tp_w*100)}% × SL−{int(sl_w*100)}% → "
              f"${best_wr_cell['per_trade']:+.2f}/trade, ${best_wr_cell['total']:+,.2f} total, "
              f"${best_wr_cell['total']/DAYS_DEFAULT:+.2f}/day "
              f"({best_wr_cell['win_pct']:.1f}% win)")


if __name__ == "__main__":
    main()
