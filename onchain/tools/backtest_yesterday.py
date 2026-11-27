#!/usr/bin/env python3
"""
backtest_yesterday.py — Fetch all tokens created yesterday by watchlisted devs,
run mcap_lib compute on each, apply our entry+exit rules retrospectively, and
report what the strategy WOULD have done vs what the live tracker captured.

Goal: validate in-sample on a full 24-hour day (not just the 3-hour window the
live tracker has been up).

Usage:
  python3 tools/backtest_yesterday.py --watchlist watchlist_LIVE_W12-W16.json
  python3 tools/backtest_yesterday.py --date 2026-04-23          # specific UTC day
"""
import argparse
import csv
import json
import os
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mcap_lib import (
    RPC, PROXY_MANAGER, TOPIC_PURCHASE, TOPIC_SALE,
    parse_trade, compute_mcaps,
)

BSC_BLOCK_TIME = 0.45

FEE, SLIP, GAS_BNB = 0.01, 0.01, 0.001
SIZE_BNB = 0.03

# Strategy rules — same as live tracker
MIN_DEV_SCORE   = 0.20
TAKE_PROFIT_X   = 5.0
STOP_LOSS_PCT   = 20.0
MIN_BUYERS_5S   = 2
MIN_BUYERS_15S  = 5
NO_KOL_EXIT_T   = 15
TERMINAL_T      = 60

KOL_WALLETS = {
    "0xbf004bff64725914ee36d03b87d6965b0ced4903": "A",
    "0xfe631cd3c9f7e879f936515265302677805f87b9": "B",
    "0x7a2363a401b2340c7941dd2eeff0196a5078d2e6": "C",
    "0x2ce9d43d1cba6ae31d7f07bfe0098dfa2d833373": "D",
    "0x085111103c78e708199e1779789eefe9529d5d3a": "E",
    "0x176e6378b7c9010f0456bee76ce3039d36dc37c8": "F",
    "0x7e8fb0392542812476d9f2d0d71c01d1fa0776c5": "G",
    "0xa7d4ffc4eca3c71af150ce302560a9d04a1d2b9f": "H",
    "0x077b9981bc8a2ca417cea41861111da63266988b": "I",
    "0x8d5624fa29526c879a1ca7560961e4c5a08089ae": "J",
    "0xa05ec35f7d1eba823cff2ed26aeaed419683742f": "K",
    "0x0cfba30f815e6209bb60480236dad04e00e5c7c9": "L",
    "0xc2c6acd377458010713e733e1b21dd6f670d091c": "M",
    "0x76a280376c5332abbbae1786a73c70116906e757": "N",
    "0x38e47fece3ea323e864c65410f6458c820eaa897": "O",
}


def load_env():
    for p in ["/home/kyi/LuminaV2/onchain/launchpad-snipe/.env", "launchpad-snipe/.env", ".env"]:
        if os.path.exists(p):
            env = {}
            with open(p) as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        k, v = line.split("=", 1)
                        env[k.strip()] = v.strip()
            return env
    return {}


def block_from_ts(rpc: RPC, ts: int) -> int:
    """Binary-search for the latest block whose timestamp <= ts."""
    latest = rpc.block_number()
    lo, hi = 0, latest
    # Use coarse approx to narrow: BSC ~0.75s/block
    # Seed with guess based on current block
    r = rpc.call("eth_getBlockByNumber", [hex(latest), False])
    latest_ts = int(r["result"]["timestamp"], 16)
    guess = latest - int((latest_ts - ts) / 0.75)
    guess = max(0, min(latest, guess))
    # Check guess, refine with small binary search
    while lo < hi:
        mid = (lo + hi + 1) // 2
        r = rpc.call("eth_getBlockByNumber", [hex(mid), False])
        if not r.get("result"):
            hi = mid - 1; continue
        bts = int(r["result"]["timestamp"], 16)
        if bts <= ts:
            lo = mid
        else:
            hi = mid - 1
    return lo


def scan_day_events(rpc: RPC, from_block: int, to_block: int) -> list:
    """Fetch all Purchase+Sale events on PROXY_MANAGER for the day."""
    events = []
    CHUNK = 2000
    start = from_block
    total_fetched = 0
    print(f"Scanning blocks {from_block}..{to_block} ({to_block-from_block+1} blocks)...")
    while start <= to_block:
        end = min(start + CHUNK - 1, to_block)
        logs = rpc.get_logs(PROXY_MANAGER, [[TOPIC_PURCHASE, TOPIC_SALE]],
                            start, end, max_chunk=CHUNK)
        total_fetched += len(logs)
        for lg in logs:
            e = parse_trade(lg)
            if e:
                events.append(e)
        print(f"  {start}..{end}  events={len(logs)}  total={total_fetched}")
        start = end + 1
    events.sort(key=lambda e: (e["block"], e["log_index"]))
    return events


def dev_name_from(wallet: str) -> str:
    return wallet.lower().removeprefix("0x")[:4]


def pnl_bnb(entry_usd: float, exit_usd: float) -> float:
    gr = exit_usd / entry_usd
    net = gr * (1 - FEE - SLIP) ** 2
    return SIZE_BNB * net - SIZE_BNB - GAS_BNB


def simulate_exit(token: str, events: list, entry_block: int, entry_mcap: float,
                  create_block: int, dev: str, is_bnb_quote: bool,
                  bnb_px_at_create: float, kol_weights: dict) -> tuple:
    """Walk checkpoints, apply rules."""
    if entry_mcap is None or entry_mcap <= 0:
        return (None, None, "invalid_entry")

    non_dev_buyers = set()
    kol_arrived_at_s = None
    kol_name = None
    peak_mcap = entry_mcap
    low_mcap = entry_mcap

    from mcap_lib import mcap_usd_from_trade

    for e in events:
        elapsed_s = (e["block"] - create_block) * BSC_BLOCK_TIME

        if e["is_buy"] and e["actor"] != dev:
            non_dev_buyers.add(e["actor"])
        if e["actor"] in KOL_WALLETS and e["is_buy"] and kol_arrived_at_s is None:
            kol_arrived_at_s = elapsed_s
            kol_name = KOL_WALLETS[e["actor"]]

        cur_mcap = mcap_usd_from_trade(e["quote_in"], e["tokens_out"],
                                        is_bnb_quote, bnb_px_at_create)
        if cur_mcap is None:
            continue
        if cur_mcap > peak_mcap: peak_mcap = cur_mcap
        if cur_mcap < low_mcap: low_mcap = cur_mcap

        # apply rules at this event's elapsed time
        ratio = cur_mcap / entry_mcap
        # SL
        if ratio <= 1 - STOP_LOSS_PCT / 100:
            return (cur_mcap, elapsed_s, f"SL{STOP_LOSS_PCT}%")
        # TP (capped)
        if ratio >= TAKE_PROFIT_X:
            return (entry_mcap * TAKE_PROFIT_X, elapsed_s, f"TP{TAKE_PROFIT_X}x")
        # dead_buyers
        n = len(non_dev_buyers)
        if elapsed_s >= 5 and n < MIN_BUYERS_5S:
            return (cur_mcap, elapsed_s, f"dead<{MIN_BUYERS_5S}@5s")
        if elapsed_s >= 15 and n < MIN_BUYERS_15S:
            return (cur_mcap, elapsed_s, f"dead<{MIN_BUYERS_15S}@15s")
        # no_kol
        kw = kol_weights.get(kol_name or "", 1.0)
        strong = kol_arrived_at_s is not None and kw >= 1.3
        if (elapsed_s >= NO_KOL_EXIT_T and kol_arrived_at_s is None and not strong):
            return (cur_mcap, elapsed_s, f"no_kol@{int(elapsed_s)}s")
        # terminal
        if elapsed_s >= TERMINAL_T:
            return (cur_mcap, elapsed_s, f"terminal@{int(elapsed_s)}s")

    # Events exhausted — use last event's mcap at whatever elapsed time
    last_ev_block = events[-1]["block"] if events else create_block
    elapsed = (last_ev_block - create_block) * BSC_BLOCK_TIME
    last_mcap = mcap_usd_from_trade(events[-1]["quote_in"], events[-1]["tokens_out"],
                                     is_bnb_quote, bnb_px_at_create) if events else entry_mcap
    return (last_mcap or entry_mcap, elapsed, "end_of_data")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--watchlist", default="/home/kyi/LuminaV2/onchain/watchlist_LIVE_W12-W16.json")
    ap.add_argument("--date", help="UTC date YYYY-MM-DD (default: yesterday)")
    ap.add_argument("--hours-utc", help="Comma-separated UTC hour range e.g. '0-24' (default)")
    ap.add_argument("--output", default="/home/kyi/LuminaV2/onchain/backtest_yesterday.csv")
    args = ap.parse_args()

    env = load_env()
    rpc_url = env.get("QUICKNODE_BSC_RPC_URL", "")
    if not rpc_url:
        print("ERROR: QUICKNODE_BSC_RPC_URL missing"); sys.exit(1)
    rpc = RPC(rpc_url)

    with open(args.watchlist) as f:
        wl = json.load(f)
    dev_scores = wl["dev_scores"]
    kol_weights = wl["kol_weights"]

    # Determine date
    now = datetime.now(timezone.utc)
    if args.date:
        day = datetime.strptime(args.date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    else:
        day = (now - timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    day_start_ts = int(day.timestamp())
    day_end_ts   = day_start_ts + 86400
    # Clamp end at now (in case "today")
    if day_end_ts > int(now.timestamp()):
        day_end_ts = int(now.timestamp())
    print(f"Backtest day: {day.strftime('%Y-%m-%d UTC')}  range=[{day_start_ts}..{day_end_ts}]")

    # Find block boundaries
    print("Resolving day boundaries to block numbers...")
    from_block = block_from_ts(rpc, day_start_ts) + 1
    to_block   = block_from_ts(rpc, day_end_ts)
    print(f"  blocks: [{from_block}..{to_block}]  ({to_block-from_block+1} blocks)")

    # Fetch all events for the day
    events = scan_day_events(rpc, from_block, to_block)
    print(f"Total events: {len(events)}")

    # Group by token
    by_token = defaultdict(list)
    for e in events:
        by_token[e["token"]].append(e)
    print(f"Unique tokens traded today: {len(by_token)}")

    # For each token: identify dev (first buy actor), check watchlist
    candidates = []
    for token, evs in by_token.items():
        first_buy = next((e for e in evs if e["is_buy"]), None)
        if not first_buy:
            continue
        dev = first_buy["actor"]
        dn = dev_name_from(dev)
        score_entry = dev_scores.get(dn, {})
        score = float(score_entry.get("score", 0.0))
        if score < MIN_DEV_SCORE:
            continue
        entry_ev = next((e for e in evs
                         if e["is_buy"] and e["actor"] != dev), None)
        candidates.append({
            "token": token, "dev": dev, "dev_name": dn, "dev_score": score,
            "events": evs, "first_buy": first_buy, "entry_ev": entry_ev,
        })

    print(f"\n=== {len(candidates)} tokens pass dev-score filter (>= {MIN_DEV_SCORE}) ===")

    # Run mcap compute + exit sim on each candidate
    trades = []
    t0 = time.time()
    for i, c in enumerate(candidates):
        if (i+1) % 10 == 0:
            print(f"  [{i+1}/{len(candidates)}] elapsed={time.time()-t0:.0f}s")

        try:
            info = compute_mcaps(rpc, c["token"], c["first_buy"]["block"],
                                  scan_blocks=500, check_migration=False,
                                  bnb_price_current=640.0)
        except Exception as e:
            continue
        if info.get("error"): continue

        is_bnb = bool(info["quote_is_bnb"])
        bnb_px = info["bnb_price_at_create"]

        entry_ev = c["entry_ev"]
        if not entry_ev: continue

        from mcap_lib import mcap_usd_from_trade
        entry_mcap = mcap_usd_from_trade(entry_ev["quote_in"], entry_ev["tokens_out"],
                                          is_bnb, bnb_px)
        if not entry_mcap or entry_mcap <= 0: continue

        # Simulate exit using events from entry onwards
        events_from_entry = [e for e in c["events"]
                             if (e["block"], e["log_index"]) >= (entry_ev["block"], entry_ev["log_index"])]
        exit_mcap, elapsed, reason = simulate_exit(
            c["token"], events_from_entry, entry_ev["block"], entry_mcap,
            c["first_buy"]["block"], c["dev"], is_bnb, bnb_px, kol_weights
        )
        if exit_mcap is None: continue

        pnl = pnl_bnb(entry_mcap, exit_mcap)
        pnl_usd = pnl * 640.0
        trades.append({
            "token": c["token"], "dev_name": c["dev_name"],
            "dev_score": round(c["dev_score"], 4),
            "create_block": c["first_buy"]["block"],
            "entry_block": entry_ev["block"],
            "entry_mcap": round(entry_mcap, 2),
            "exit_mcap": round(exit_mcap, 2),
            "exit_reason": reason,
            "hold_s": round(elapsed or 0, 1),
            "n_buyers": sum(1 for e in events_from_entry
                            if e["is_buy"] and e["actor"] != c["dev"]),
            "kol": next((KOL_WALLETS.get(e["actor"], "")
                          for e in events_from_entry if e["actor"] in KOL_WALLETS), ""),
            "pnl_bnb": round(pnl, 6),
            "pnl_usd": round(pnl_usd, 2),
        })

    # Write results
    if trades:
        fields = list(trades[0].keys())
        with open(args.output, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fields)
            w.writeheader()
            w.writerows(trades)

    # Report
    print(f"\n=== RETROSPECTIVE RESULTS — {day.strftime('%Y-%m-%d UTC')} ===")
    total = sum(t["pnl_usd"] for t in trades)
    wins = sum(1 for t in trades if t["pnl_usd"] > 0)
    n = len(trades)
    print(f"n={n}  total_pnl=${total:+.2f}  wins={wins} ({100*wins/n if n else 0:.0f}%)")

    # by reason
    by_reason = defaultdict(lambda: {'n': 0, 'pnl': 0.0})
    for t in trades:
        r = t["exit_reason"].split('@')[0].split('<')[0]
        by_reason[r]['n'] += 1; by_reason[r]['pnl'] += t["pnl_usd"]
    print(f"\n{'reason':<20} {'n':>4} {'pnl_usd':>10} {'avg':>8}")
    for r, s in sorted(by_reason.items(), key=lambda x: -x[1]['pnl']):
        print(f"{r:<20} {s['n']:>4} {s['pnl']:>+10.2f} {s['pnl']/s['n']:>+8.2f}")

    # by dev
    by_dev = defaultdict(lambda: {'n': 0, 'w': 0, 'pnl': 0.0})
    for t in trades:
        d = by_dev[t["dev_name"]]
        d['n'] += 1; d['pnl'] += t["pnl_usd"]
        if t["pnl_usd"] > 0: d['w'] += 1
    print(f"\n{'dev':<6} {'n':>4} {'w':>4} {'win%':>6} {'pnl':>10}")
    for d, s in sorted(by_dev.items(), key=lambda x: -x[1]['pnl']):
        print(f"{d:<6} {s['n']:>4} {s['w']:>4} {s['w']/s['n']*100:>5.1f}% {s['pnl']:>+10.2f}")

    # by hour UTC
    by_hour = defaultdict(lambda: {'n': 0, 'w': 0, 'pnl': 0.0})
    for t in trades:
        # Get block timestamp approximately: day_start_ts + (create_block - from_block) * 0.75
        block_ts = day_start_ts + (t["create_block"] - from_block) * BSC_BLOCK_TIME
        h = datetime.fromtimestamp(block_ts, tz=timezone.utc).hour
        by_hour[h]['n'] += 1; by_hour[h]['pnl'] += t["pnl_usd"]
        if t["pnl_usd"] > 0: by_hour[h]['w'] += 1
    print(f"\n=== By hour UTC ===")
    print(f"{'hour':<6} {'n':>4} {'w':>4} {'win%':>6} {'pnl_usd':>10}")
    for h in sorted(by_hour.keys()):
        s = by_hour[h]
        print(f"{h:02d}:00 {s['n']:>4} {s['w']:>4} "
              f"{s['w']/s['n']*100 if s['n'] else 0:>5.1f}% {s['pnl']:>+10.2f}")

    print(f"\nWrote per-token detail to {args.output}")


if __name__ == "__main__":
    main()
