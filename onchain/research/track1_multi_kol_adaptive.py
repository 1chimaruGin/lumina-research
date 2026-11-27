#!/usr/bin/env python3
"""
track1_multi_kol_adaptive.py — apply D-kelly adaptive exit to all 6 positive-EV KOLs.

For each KOL in {D, G, J, M, K, H}:
  1. Pull their $400+ buys over last N days (Moralis tx-list + QN receipts).
  2. Pull 200-block event windows.
  3. Grid-search trail params: arm ∈ {0.15, 0.20, 0.30, 0.40}, trail ∈ {0.10, 0.15, 0.20}, hard_SL=-30%.
  4. Find per-KOL best config (max win % with $/trade > 0, and max $/trade).
  5. Combine into portfolio: assume we copy ALL 6 KOLs concurrently
     with each one's best config (or shared config).
  6. Output per-KOL summary + portfolio total.

Uses lumina._kol_clean as our "tracked snipers" set for reference,
but copies the 6 specific named KOLs.
"""
import json, csv, sys, time, urllib.request, urllib.parse
from pathlib import Path
from collections import defaultdict
from datetime import timezone, timedelta, datetime

KOL_WALLETS = {
    "0x2ce9d43d1cba6ae31d7f07bfe0098dfa2d833373": "D",
    "0x7e8fb0392542812476d9f2d0d71c01d1fa0776c5": "G",
    "0xa7d4ffc4eca3c71af150ce302560a9d04a1d2b9f": "H",
    "0x8d5624fa29526c879a1ca7560961e4c5a08089ae": "J",
    "0xa05ec35f7d1eba823cff2ed26aeaed419683742f": "K",
    "0xc2c6acd377458010713e733e1b21dd6f670d091c": "M",
}
PROXY_MANAGER = "0x5c952063c7fc8610ffdb798152d69f0b9550762b"
TOPIC_PURCHASE = "0x7db52723a3b2cdd6164364b3b766e65e540d7be48ffa89582956d8eaebe62942"
TOPIC_SALE     = "0x0a5575b3648bae2210cee56bf33254cc1ddfbc7bf637c0af2ac18b14fb1bae19"

BNB_USD = 640.0
SIZE_BNB = 0.03
FEE_PER_SIDE = 0.01
GAS_BNB = 0.00056
TOTAL_SUPPLY = 1_000_000_000
MIN_KOL_BNB = 0.625
MAX_HOLD_BLK = 200
HARD_SL_PCT = 0.30

ARM_GRID   = [0.15, 0.20, 0.30, 0.40, 0.50]
TRAIL_GRID = [0.10, 0.15, 0.20, 0.25]

DAYS = 30
CACHE_DIR = Path("/home/kyi/LuminaV2/onchain/research/cache_multi_kol")
CACHE_DIR.mkdir(parents=True, exist_ok=True)
OUT_MD = Path("/home/kyi/LuminaV2/onchain/research/2026-05-14_track1_multi_kol.md")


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
            req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read())
        except Exception:
            if attempt == retries - 1: raise
            time.sleep(2 ** attempt)


def moralis_get(env, path, params=None):
    parts = [f"{k}={v}" for k, v in (params or {}).items()]
    url = f"https://deep-index.moralis.io/api/v2.2{path}?" + "&".join(parts)
    req = urllib.request.Request(url, headers={
        "accept": "application/json", "X-API-Key": env["MORALIS_API_KEY"],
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


def sim_trail(events, em, arm, trail, hard_sl=HARD_SL_PCT):
    sl_thresh = em * (1 - hard_sl)
    arm_thresh = em * (1 + arm)
    armed = False
    peak = em
    last = em
    for e in events:
        m = mcap(e["quote_in"], e["tokens_out"])
        if m <= 0: continue
        if m > em * 50 and e["quote_in"] < 1e15: continue
        last = m
        if m > peak: peak = m
        if not armed and peak >= arm_thresh:
            armed = True
        if m <= sl_thresh:
            return pnl_copy(em, m), "sl"
        if armed and m <= peak * (1 - trail):
            return pnl_copy(em, m), "trail"
    return pnl_copy(em, last), "end"


def pull_kol_data(kol_wallet, kol_name, env, qn, current_block, start_blk):
    cache = CACHE_DIR / f"{kol_name}_last{DAYS}d.json"
    if cache.exists():
        return json.loads(cache.read_text())

    print(f"  [{kol_name}] Moralis tx list…", flush=True)
    txs, cursor, pages = [], None, 0
    while True:
        params = {"chain": "bsc", "order": "DESC", "limit": 100, "from_block": start_blk}
        if cursor: params["cursor"] = cursor
        r = moralis_get(env, f"/wallets/{kol_wallet}/history", params)
        page = r.get("result", [])
        txs.extend(page)
        cursor = r.get("cursor")
        pages += 1
        if not cursor or not page or pages >= 60: break
    out_txs = [t["hash"] for t in txs
               if (t.get("from_address") or "").lower() == kol_wallet]
    print(f"  [{kol_name}] {len(txs)} txs ({pages}p), {len(out_txs)} outgoing", flush=True)

    print(f"  [{kol_name}] receipts for qualifying buys…", flush=True)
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
            if not ev or ev["actor"] != kol_wallet: continue
            qi_bnb = ev["quote_in"] / 1e18
            if qi_bnb >= MIN_KOL_BNB:
                qualifying.append({**ev, "qi_bnb": qi_bnb})
            break
        time.sleep(0.03)
    print(f"  [{kol_name}] qualifying buys ≥ $400: {len(qualifying)}", flush=True)

    print(f"  [{kol_name}] event windows (5-blk chunks)…", flush=True)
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
                                   "quote_in": ev["quote_in"], "tokens_out": ev["tokens_out"]})
            time.sleep(0.03)
        events.sort(key=lambda e: (e["block"], e["log_index"]))
        data.append({"tx_hash": buy["tx_hash"], "token": token,
                     "kol_block": buy["block"], "kol_qi_bnb": buy["qi_bnb"],
                     "events": events})
        if (i + 1) % 50 == 0:
            print(f"    [{kol_name}] {i+1}/{len(qualifying)}", flush=True)

    cache.write_text(json.dumps(data))
    return data


def build_trades(data):
    trades = []
    for d in data:
        kb = d["kol_block"]
        plus1 = next((e for e in d["events"] if e["block"] > kb), None)
        if not plus1: continue
        eb = plus1["block"]
        em = mcap(plus1["quote_in"], plus1["tokens_out"])
        if em <= 0: continue
        post = [e for e in d["events"]
                if e["block"] > eb and e["block"] - eb <= MAX_HOLD_BLK]
        trades.append({"em": em, "events": post, "kol_qi": d["kol_qi_bnb"]})
    return trades


def grid_per_kol(trades, name):
    """Return list of (arm, trail, n, pnl, win_pct, $/trade)."""
    rows = []
    for arm in ARM_GRID:
        for trail in TRAIL_GRID:
            results = [sim_trail(t["events"], t["em"], arm, trail) for t in trades]
            total = sum(p for p, _ in results)
            n = len(results)
            wins = sum(1 for p, _ in results if p > 0)
            rows.append({
                "arm": arm, "trail": trail, "n": n, "total": total,
                "per_trade": total / max(1, n),
                "win_pct": 100 * wins / max(1, n),
            })
    return rows


def main():
    env = load_env()
    qn = env["QUICKNODE_BSC_RPC_URL"]
    current = int(rpc(qn, "eth_blockNumber", [])["result"], 16)
    start_blk = current - int(DAYS * 86400 / 0.45)
    print(f"Window: {start_blk:,} → {current:,} ({DAYS} days)\n")

    all_data = {}
    for wallet, name in KOL_WALLETS.items():
        print(f"=== KOL {name} ({wallet[:12]}…) ===")
        all_data[name] = pull_kol_data(wallet, name, env, qn, current, start_blk)
        print()

    # Per-KOL grid
    per_kol_best = {}
    per_kol_best_winrate = {}
    for name, data in all_data.items():
        trades = build_trades(data)
        if not trades:
            per_kol_best[name] = None
            continue
        rows = grid_per_kol(trades, name)
        # Best by $/trade
        best = max(rows, key=lambda r: r["per_trade"])
        per_kol_best[name] = best
        # Best by win % among positive-EV
        pos = [r for r in rows if r["per_trade"] > 0]
        if pos:
            per_kol_best_winrate[name] = max(pos, key=lambda r: r["win_pct"])
        print(f"[{name}] {len(trades)} trades  best $/trade: "
              f"arm=+{int(best['arm']*100)}% trail={int(best['trail']*100)}% → "
              f"${best['per_trade']:+.2f}/trade  win%={best['win_pct']:.0f}%  "
              f"${best['total']:+,.0f} total")

    # Portfolio: shared config (default D-kelly arm=+20% trail=10%)
    print("\n=== Portfolio (shared D-kelly config: arm=+20% trail=10% SL=-30%) ===")
    portfolio = {"n": 0, "pnl": 0.0, "wins": 0, "per_kol": {}}
    for name, data in all_data.items():
        trades = build_trades(data)
        results = [sim_trail(t["events"], t["em"], 0.20, 0.10) for t in trades]
        total = sum(p for p, _ in results)
        n = len(results)
        wins = sum(1 for p, _ in results if p > 0)
        portfolio["n"] += n
        portfolio["pnl"] += total
        portfolio["wins"] += wins
        portfolio["per_kol"][name] = {
            "n": n, "total": total, "win": 100*wins/max(1,n),
            "per_trade": total/max(1,n),
        }
        print(f"  [{name}] n={n:>4} win%={100*wins/max(1,n):>4.1f}% "
              f"$/trade=${total/max(1,n):+.2f} total=${total:+,.0f}")
    print(f"\nPortfolio total: n={portfolio['n']}  pnl=${portfolio['pnl']:+,.0f}  "
          f"win%={100*portfolio['wins']/max(1,portfolio['n']):.1f}%  "
          f"$/day=${portfolio['pnl']/DAYS:+.2f}")

    # Portfolio: per-KOL best (each KOL its own best config)
    print("\n=== Portfolio (per-KOL best $/trade config) ===")
    p2 = {"n": 0, "pnl": 0.0, "wins": 0}
    for name, data in all_data.items():
        if not per_kol_best.get(name): continue
        trades = build_trades(data)
        b = per_kol_best[name]
        results = [sim_trail(t["events"], t["em"], b["arm"], b["trail"]) for t in trades]
        total = sum(p for p, _ in results)
        n = len(results)
        wins = sum(1 for p, _ in results if p > 0)
        p2["n"] += n; p2["pnl"] += total; p2["wins"] += wins
        print(f"  [{name}] arm=+{int(b['arm']*100)}% trail={int(b['trail']*100)}% "
              f"n={n:>4} win%={100*wins/max(1,n):>4.1f}% $/trade=${total/max(1,n):+.2f} "
              f"total=${total:+,.0f}")
    print(f"\nPortfolio (per-KOL best): n={p2['n']}  pnl=${p2['pnl']:+,.0f}  "
          f"win%={100*p2['wins']/max(1,p2['n']):.1f}%  $/day=${p2['pnl']/DAYS:+.2f}")

    # Write markdown
    md = ["# Track 1: Multi-KOL adaptive portfolio (30d) — 2026-05-14\n"]
    md.append(f"Window: last {DAYS} days  ·  position 0.03 BNB  ·  hard_SL=−30%\n")
    md.append("## Per-KOL best (max $/trade)\n")
    md.append("| KOL | Trades | arm | trail | $/trade | win % | Total | $/day |")
    md.append("|---|---|---|---|---|---|---|---|")
    for name in ["D", "G", "J", "M", "K", "H"]:
        b = per_kol_best.get(name)
        if not b:
            md.append(f"| {name} | 0 | — | — | — | — | — | — |")
            continue
        md.append(f"| {name} | {b['n']} | +{int(b['arm']*100)}% | {int(b['trail']*100)}% | "
                  f"**${b['per_trade']:+.2f}** | {b['win_pct']:.1f}% | "
                  f"${b['total']:+,.0f} | ${b['total']/DAYS:+.2f} |")
    md.append("")

    md.append("## Per-KOL best WIN-RATE (positive-EV only)\n")
    md.append("| KOL | Trades | arm | trail | win % | $/trade | Total |")
    md.append("|---|---|---|---|---|---|---|")
    for name in ["D", "G", "J", "M", "K", "H"]:
        b = per_kol_best_winrate.get(name)
        if not b: continue
        md.append(f"| {name} | {b['n']} | +{int(b['arm']*100)}% | {int(b['trail']*100)}% | "
                  f"**{b['win_pct']:.1f}%** | ${b['per_trade']:+.2f} | ${b['total']:+,.0f} |")
    md.append("")

    md.append("## Portfolio: ALL 6 KOLs with shared D-kelly config\n")
    md.append("| KOL | Trades | win % | $/trade | Total |")
    md.append("|---|---|---|---|---|")
    for name in ["D", "G", "J", "M", "K", "H"]:
        s = portfolio["per_kol"].get(name)
        if not s: continue
        md.append(f"| {name} | {s['n']} | {s['win']:.1f}% | ${s['per_trade']:+.2f} | ${s['total']:+,.0f} |")
    md.append(f"| **TOTAL** | **{portfolio['n']}** | **{100*portfolio['wins']/max(1,portfolio['n']):.1f}%** | "
              f"**${portfolio['pnl']/max(1,portfolio['n']):+.2f}** | **${portfolio['pnl']:+,.0f}** |")
    md.append(f"\n**$/day at 0.03 BNB: ${portfolio['pnl']/DAYS:+.2f}**")
    md.append("")

    md.append("## Portfolio: per-KOL best config (each its own arm/trail)\n")
    md.append(f"**$/day at 0.03 BNB: ${p2['pnl']/DAYS:+.2f}**  "
              f"({p2['n']} trades, {100*p2['wins']/max(1,p2['n']):.1f}% win)")

    OUT_MD.write_text("\n".join(md))
    print(f"\nMD: {OUT_MD}")


if __name__ == "__main__":
    main()
