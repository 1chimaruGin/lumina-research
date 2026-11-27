#!/usr/bin/env python3
"""
walk_forward_onchain.py — Unbiased walk-forward backtest using raw on-chain data.

No Dune pre-filter. Scans PROXY_MANAGER events for the full analysis period,
builds per-token summary, then walks forward day-by-day with daily 5-day retraining.

  Scan once:  [start-5d .. end+1d]        (single event pull, cached to JSON)
  For each target day D:
    train   = per-token summaries with create_day in [D-5, D-1]
    test    = summaries from day D
    dev_scr = compute from train (all devs observed, not pre-filtered)
    apply filter (score >= MIN) + simulate exit rules

Cache is at /tmp/walk_forward_onchain_cache.json — re-use across runs.

Usage:
  python3 tools/walk_forward_onchain.py --from 2026-04-01 --to 2026-04-19
  python3 tools/walk_forward_onchain.py --from 2026-04-01 --to 2026-04-23 --min-dev-score 0.50
"""
import argparse
import csv
import json
import os
import sys
import time
from collections import defaultdict, Counter
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mcap_lib import (
    RPC, PROXY_MANAGER, TOPIC_PURCHASE, TOPIC_SALE,
    parse_trade, mcap_usd_from_trade, INITIAL_RESERVE, TOTAL_SUPPLY,
)

JST = timezone(timedelta(hours=9))
UTC = timezone.utc
BSC_BLOCK_TIME = 0.45

# Scoring
MIN_KOL_WEIGHT_N      = 20
WASH_TRADE_MIN_TOKENS = 5
WASH_TRADE_SHARE      = 0.80
WASH_TRADE_CV         = 0.15
MIN_DEV_TOTAL_TOKENS  = 5
MIN_DEV_ATTRACT       = 0.0   # filtering happens at strategy layer, not here

# Strategy
TAKE_PROFIT_X   = 5.0
STOP_LOSS_PCT   = 20.0
TERMINAL_T      = 60
NO_KOL_T        = 15

# IMPROVEMENT #4: per-KOL TP/terminal scaled by kol_weight²
PER_KOL_TP_MIN   = 2.0
PER_KOL_TP_MAX   = 15.0
PER_KOL_TERM_MIN = 30
PER_KOL_TERM_MAX = 180
WEAK_KOL_WEIGHT  = 0.90  # weak KOL → take small profit early

# IMPROVEMENT #2: pair-score thresholds
# Milder tuning — weak-exit at <1.0 (not 1.5) so we don't exit on marginal pairs
PAIR_TRUSTED_SMOOTHED = 3.0
PAIR_WEAK_SMOOTHED    = 1.0   # was 1.5 — too aggressive
PAIR_WEAK_MIN_RATIO   = 1.10  # only take profit if already up 10% (was 2%)

# IMPROVEMENT #3: time-of-day JST — milder
HOT_HOURS_JST   = {4, 5, 6, 7, 8, 9, 10}
COLD_HOURS_JST  = {0, 1, 2, 3, 23}
HOT_HOURS_MULT  = 0.85   # was 0.60 — too aggressive, let in low-score devs
COLD_HOURS_MULT = 1.15   # was 1.25

# ANTI-MANIPULATION SIGNALS
# #1 Bundle detection: non-dev, non-KOL buyer count in [create_block, create_block+1]
BUNDLE_WINDOW_BLOCKS = 1
BUNDLE_MAX_NON_DEV   = 3

# #3 Sell-ratio exit: if sells/(buys+sells) >= threshold in 10-30s window → exit
SELL_RATIO_T_MIN      = 10
SELL_RATIO_T_MAX      = 30
SELL_RATIO_MIN_EVENTS = 5
SELL_RATIO_THRESHOLD  = 0.40

# Cache schema version — bump when summary fields change to invalidate old caches
CACHE_SCHEMA = 2

# Real-time dev blacklist (improvement)
BLACKLIST_MIN_TRADES   = 15
BLACKLIST_MAX_WIN_RATE = 0.20
BLACKLIST_MAX_AVG_PNL  = -0.0005  # BNB per trade

SIZE_BNB = 0.03
FEE, SLIP, GAS_BNB = 0.01, 0.01, 0.001   # defaults; can be overridden via CLI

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
    for p in ["/home/kyi/LuminaV2/onchain/launchpad-snipe/.env", "launchpad-snipe/.env"]:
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
    """Full binary search over [0, latest]. ~27 RPC calls; reliable even with
    drifting block times."""
    latest = rpc.block_number()
    lo, hi = 0, latest
    while lo < hi:
        mid = (lo + hi + 1) // 2
        r = rpc.call("eth_getBlockByNumber", [hex(mid), False])
        if not r.get("result"): hi = mid - 1; continue
        bts = int(r["result"]["timestamp"], 16)
        if bts <= ts: lo = mid
        else:         hi = mid - 1
    return lo


def scan_events_bulk(rpc: RPC, from_block: int, to_block: int) -> list:
    events = []
    CHUNK = 2000
    start = from_block
    total_chunks = (to_block - from_block + CHUNK - 1) // CHUNK
    chunk_idx = 0
    t0 = time.time()
    while start <= to_block:
        end = min(start + CHUNK - 1, to_block)
        try:
            logs = rpc.get_logs(PROXY_MANAGER, [[TOPIC_PURCHASE, TOPIC_SALE]],
                                start, end, max_chunk=CHUNK)
        except Exception as e:
            print(f"  [warn] chunk {start}..{end}: {e}"); start = end + 1; continue
        for lg in logs:
            e = parse_trade(lg)
            if e: events.append(e)
        chunk_idx += 1
        if chunk_idx % 10 == 0 or chunk_idx == total_chunks:
            elapsed = time.time() - t0
            rate = chunk_idx / elapsed if elapsed > 0 else 0
            eta  = (total_chunks - chunk_idx) / rate if rate > 0 else 0
            print(f"  chunk {chunk_idx}/{total_chunks}  blocks={start}  "
                  f"events={len(events)}  rate={rate:.1f}/s  ETA {eta:.0f}s")
        start = end + 1
    events.sort(key=lambda e: (e["block"], e["log_index"]))
    return events


def build_token_summaries(events: list, block_times: dict) -> list:
    """
    Group events by token, compute per-token summary with mcap_tN + buyer counts.
    Assumes BNB quote (USD1 pairs will have slightly wrong mcap but rare).
    Uses global BNB_USD = 640 (variance ~3% over period, acceptable for backtest).
    """
    BNB_USD = 640.0
    TIME_WINDOWS = [5, 10, 15, 30, 45, 60, 120]

    by_token = defaultdict(list)
    for e in events:
        by_token[e["token"]].append(e)

    summaries = []
    for token, evs in by_token.items():
        first_buy = next((e for e in evs if e["is_buy"]), None)
        if not first_buy:
            continue
        dev = first_buy["actor"]
        create_block = first_buy["block"]
        create_ts = block_times.get(create_block) or 0

        # Entry = first non-dev buy
        entry_ev = next((e for e in evs if e["is_buy"] and e["actor"] != dev), None)

        # Dev's multiple buys in creation block (for post-buy peak skipping)
        dev_buys_cb = [e for e in evs if e["block"] == create_block
                       and e["is_buy"] and e["actor"] == dev]

        # Compute mcap per event assuming BNB quote
        def mcap_of(ev):
            if ev["tokens_out"] == 0: return None
            price = ev["quote_in"] / ev["tokens_out"]
            return price * TOTAL_SUPPLY * BNB_USD

        # Entry mcap
        entry_mcap = mcap_of(entry_ev) if entry_ev else None
        if not entry_mcap or entry_mcap <= 0:
            continue

        # KOL arrival
        kol_name = None
        secs_to_kol = None
        for e in evs:
            if e["actor"] in KOL_WALLETS and e["is_buy"]:
                kol_name = KOL_WALLETS[e["actor"]]
                secs_to_kol = (e["block"] - create_block) * BSC_BLOCK_TIME
                break

        # mcap at each time window + uniq buyers + buy/sell counts (for sell-ratio exit)
        mcap_at = {}
        buyers_at = {}
        n_buys_at = {}
        n_sells_at = {}
        for t in TIME_WINDOWS:
            cutoff = create_block + int(round(t / BSC_BLOCK_TIME))
            # last event's mcap before cutoff
            last_mcap = entry_mcap
            buyer_set = set()
            n_buys = n_sells = 0
            for e in evs:
                if e["block"] > cutoff: break
                mu = mcap_of(e)
                if mu is not None: last_mcap = mu
                if e["is_buy"]:
                    n_buys += 1
                    if e["actor"] != dev:
                        buyer_set.add(e["actor"])
                else:
                    n_sells += 1
            mcap_at[t] = last_mcap
            buyers_at[t] = len(buyer_set)
            n_buys_at[t] = n_buys
            n_sells_at[t] = n_sells

        # #1 Bundle detection — distinct non-dev, non-KOL buyers in creation window
        bundle_cutoff = create_block + BUNDLE_WINDOW_BLOCKS
        bundle_set = set()
        for e in evs:
            if e["block"] > bundle_cutoff: break
            if e["is_buy"] and e["actor"] != dev and e["actor"] not in KOL_WALLETS:
                bundle_set.add(e["actor"])
        bundle_buyers = len(bundle_set)

        # Peak mcap across all events
        peak_mcap = entry_mcap
        final_mcap = entry_mcap
        for e in evs:
            mu = mcap_of(e)
            if mu is not None:
                final_mcap = mu
                if e["is_buy"] and mu > peak_mcap:
                    peak_mcap = mu

        summaries.append({
            "token": token,
            "dev": dev,
            "dev_name": dev[2:6],
            "create_block": create_block,
            "create_ts": create_ts,
            "create_day_jst": datetime.fromtimestamp(create_ts, tz=UTC).astimezone(JST).date().isoformat()
                              if create_ts else None,
            "has_kol": kol_name is not None,
            "kol": kol_name,
            "secs_to_kol": secs_to_kol,
            "entry_mcap": entry_mcap,
            "peak_mcap": peak_mcap,
            "final_mcap": final_mcap,
            "peak_mult": peak_mcap / entry_mcap if entry_mcap else 1.0,
            "mcap_at": mcap_at,
            "buyers_at": buyers_at,
            "n_buys_at": n_buys_at,
            "n_sells_at": n_sells_at,
            "bundle_buyers": bundle_buyers,
        })
    return summaries


def median(lst):
    s = sorted(lst)
    n = len(s)
    return s[n//2] if n else 0.0


def compute_dev_scores(train_summaries: list) -> dict:
    kol_rows = [r for r in train_summaries if r["has_kol"]]
    washers = set()
    by_dev_kol = defaultdict(list)
    for r in kol_rows:
        by_dev_kol[r["dev_name"]].append(r)
    for dev, drows in by_dev_kol.items():
        if len(drows) < WASH_TRADE_MIN_TOKENS: continue
        kols = Counter(d["kol"] for d in drows)
        top_n = kols.most_common(1)[0][1]
        share = top_n / len(drows)
        if share < WASH_TRADE_SHARE: continue
        pms = [d["peak_mult"] for d in drows]
        cv = (max(pms) - min(pms)) / (sum(pms)/len(pms)) if sum(pms) else 0
        if cv <= WASH_TRADE_CV:
            washers.add(dev)

    by_dev = defaultdict(list)
    for r in train_summaries:
        if r["dev_name"] in washers: continue
        by_dev[r["dev_name"]].append(r)

    scores = {}
    for dev, drows in by_dev.items():
        n_tot = len(drows)
        if n_tot < MIN_DEV_TOTAL_TOKENS: continue
        n_kol = sum(1 for d in drows if d["has_kol"])
        attract = n_kol / n_tot
        if attract < MIN_DEV_ATTRACT: continue
        kol_pms = [d["peak_mult"] for d in drows if d["has_kol"]]
        med_pm = median(kol_pms) if kol_pms else 1.0
        dump_rows = [d for d in drows if not d["has_kol"]]
        dump_big = sum(1 for d in dump_rows
                       if d["final_mcap"] and d["entry_mcap"]
                       and (d["entry_mcap"] - d["final_mcap"]) / d["entry_mcap"] > 0.5)
        dump_rate = dump_big / len(dump_rows) if dump_rows else 0.0
        scores[dev] = {
            "n_total": n_tot, "n_kol": n_kol,
            "attract": attract, "med_pm": med_pm, "dump_rate": dump_rate,
            "score": attract * med_pm * (1 - dump_rate),
        }
    return scores


def simulate_exit(summary: dict, kol_weights: dict, pair_scores: dict,
                  use_kol_w: bool = True, use_pair: bool = True,
                  use_sell_ratio: bool = True) -> tuple:
    """
    Progressive exit. Improvements:
      #2 pair-score override (use_pair)
      #4 per-KOL TP/terminal scaled by kol_weight² (use_kol_w)
      sell-ratio exit (use_sell_ratio): detect distribution before peak drops
    """
    entry = summary["entry_mcap"]
    secs_to_kol = summary["secs_to_kol"]
    kol_name    = summary.get("kol")
    dev_name    = summary.get("dev_name", "")
    kol_weight  = kol_weights.get(kol_name or "", 1.0)
    kol_arrived = lambda t: secs_to_kol is not None and secs_to_kol <= t

    checkpoints = [5, 10, 15, 30, 45, 60, 120, 180]

    for t in checkpoints:
        mcap = summary["mcap_at"].get(t, entry)
        ratio = mcap / entry
        buyers = summary["buyers_at"].get(t, 0)
        has_kol = kol_arrived(t)

        # IMPROVEMENT #4: per-KOL TP/terminal — milder (linear, floor raised)
        if use_kol_w and has_kol:
            w = float(kol_weight)
            # Linear scaling w instead of w² — less aggressive
            effective_tp = max(PER_KOL_TP_MIN, min(PER_KOL_TP_MAX, TAKE_PROFIT_X * w))
            effective_terminal = max(PER_KOL_TERM_MIN,
                                     min(PER_KOL_TERM_MAX, int(TERMINAL_T * w)))
        else:
            effective_tp = TAKE_PROFIT_X
            effective_terminal = TERMINAL_T

        # IMPROVEMENT #2: pair-score override
        if use_pair and has_kol and dev_name:
            pair_key = f"{dev_name}|{kol_name}"
            ps = pair_scores.get(pair_key)
            if ps:
                smoothed = float(ps.get("smoothed", 0))
                if smoothed >= PAIR_TRUSTED_SMOOTHED:
                    effective_tp = max(effective_tp, 12.0)
                    effective_terminal = max(effective_terminal, 180)
                elif smoothed < PAIR_WEAK_SMOOTHED and ratio > PAIR_WEAK_MIN_RATIO:
                    return (mcap, f"pair_weak({dev_name}|{kol_name})")

        # Stop loss
        if ratio <= 1 - STOP_LOSS_PCT / 100:
            return (mcap, f"SL{STOP_LOSS_PCT}%")
        # Take profit
        if ratio >= effective_tp:
            return (entry * effective_tp, f"TP{effective_tp:.1f}x")
        # Weak KOL: take small profit
        has_weak_kol = use_kol_w and has_kol and kol_weight <= WEAK_KOL_WEIGHT
        if has_weak_kol and ratio > 1.05:
            return (mcap, f"weak_kol({kol_name})")
        # #3: Sell-ratio exit — catches distribution phase early
        if use_sell_ratio and SELL_RATIO_T_MIN <= t <= SELL_RATIO_T_MAX:
            nb = summary.get("n_buys_at", {}).get(t, 0)
            ns = summary.get("n_sells_at", {}).get(t, 0)
            total = nb + ns
            if total >= SELL_RATIO_MIN_EVENTS and ns / total >= SELL_RATIO_THRESHOLD:
                return (mcap, f"sell_ratio({ns}/{total})")
        # Dead-token kill
        if t == 5 and buyers < 2:
            return (mcap, "dead<2@5s")
        if t == 15 and buyers < 5:
            return (mcap, "dead<5@15s")
        # No-KOL exit
        if t >= NO_KOL_T and not has_kol:
            return (mcap, f"no_kol@{t}s")
        # Terminal
        if t >= effective_terminal:
            return (mcap, f"terminal@{t}s")

    return (summary["mcap_at"].get(120) or summary["mcap_at"].get(60) or entry, "fallback")


def adjusted_min_score(base: float, jst_hour: int, use_tod: bool) -> float:
    """IMPROVEMENT #3: adjust threshold by JST hour-of-day."""
    if not use_tod:
        return base
    if jst_hour in HOT_HOURS_JST:
        return base * HOT_HOURS_MULT
    if jst_hour in COLD_HOURS_JST:
        return base * COLD_HOURS_MULT
    return base


def trade_pnl(entry, exit_):
    gross = exit_ / entry
    net = gross * (1 - FEE - SLIP) ** 2
    return SIZE_BNB * net - SIZE_BNB - GAS_BNB


def get_block_times(rpc: RPC, from_block: int, to_block: int, sample_every: int = 500) -> dict:
    """Sample block timestamps every N blocks; linearly interpolate in between."""
    times = {}
    samples = list(range(from_block, to_block + 1, sample_every))
    samples.append(to_block)
    print(f"Sampling {len(samples)} block timestamps...")
    for b in samples:
        r = rpc.call("eth_getBlockByNumber", [hex(b), False])
        if r.get("result"):
            times[b] = int(r["result"]["timestamp"], 16)
    # Linear-interpolate for intermediate blocks
    sorted_samples = sorted(times.keys())
    full_times = {}
    for i in range(len(sorted_samples) - 1):
        a, b = sorted_samples[i], sorted_samples[i+1]
        ta, tb = times[a], times[b]
        dt = (tb - ta) / max(1, b - a)
        for blk in range(a, b + 1):
            full_times[blk] = int(ta + dt * (blk - a))
    full_times[to_block] = times[to_block]
    return full_times


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="frm", default="2026-04-01")
    ap.add_argument("--to",   dest="to_",  default="2026-04-19")
    ap.add_argument("--min-dev-score", type=float, default=0.50)
    ap.add_argument("--cache", default="/tmp/walk_forward_onchain_cache.json")
    ap.add_argument("--no-cache", action="store_true")
    ap.add_argument("--no-kol-weighting", action="store_true",
                    help="Disable per-KOL TP/terminal scaling (#4)")
    ap.add_argument("--no-pair-score", action="store_true",
                    help="Disable pair-score overrides (#2)")
    ap.add_argument("--no-tod", action="store_true",
                    help="Disable time-of-day threshold adjustment (#3)")
    ap.add_argument("--no-blacklist", action="store_true",
                    help="Disable real-time dev blacklist")
    ap.add_argument("--no-bundle", action="store_true",
                    help="Disable bundle detection (accept all tokens regardless of wash-bundle signal)")
    ap.add_argument("--no-sell-ratio", action="store_true",
                    help="Disable sell-ratio early exit")
    ap.add_argument("--size-bnb", type=float, default=None,
                    help="Position size in BNB (default 0.03)")
    ap.add_argument("--gas-bnb",  type=float, default=None,
                    help="Round-trip gas cost in BNB (default 0.001)")
    args = ap.parse_args()
    # Apply CLI overrides
    global SIZE_BNB, GAS_BNB
    if args.size_bnb is not None: SIZE_BNB = args.size_bnb
    if args.gas_bnb  is not None: GAS_BNB  = args.gas_bnb

    env = load_env()
    rpc = RPC(env.get("QUICKNODE_BSC_RPC_URL", ""))

    frm = datetime.strptime(args.frm, "%Y-%m-%d").replace(tzinfo=JST).date()
    to  = datetime.strptime(args.to_, "%Y-%m-%d").replace(tzinfo=JST).date()

    # Scan window: need 5 days prior for first training, thru end of `to`
    scan_start = frm - timedelta(days=6)
    scan_end   = to + timedelta(days=1)
    start_ts = int(datetime(scan_start.year, scan_start.month, scan_start.day,
                             tzinfo=JST).timestamp())
    end_ts   = int(datetime(scan_end.year, scan_end.month, scan_end.day,
                             tzinfo=JST).timestamp())
    now_ts = int(time.time())
    if end_ts > now_ts: end_ts = now_ts
    print(f"Walk-forward: {frm} → {to}  scan window {scan_start} → {scan_end}")

    # Load cache if exists
    summaries = None
    if not args.no_cache and os.path.exists(args.cache):
        try:
            with open(args.cache) as f:
                cache = json.load(f)
            if (cache.get("schema_version") == CACHE_SCHEMA
                    and cache.get("start_ts") == start_ts
                    and cache.get("end_ts") == end_ts):
                print(f"Using cache: {args.cache}")
                summaries = cache["summaries"]
                # Deserialize per-window dict keys back to int
                for s in summaries:
                    s["mcap_at"]    = {int(k): v for k, v in s["mcap_at"].items()}
                    s["buyers_at"]  = {int(k): v for k, v in s["buyers_at"].items()}
                    s["n_buys_at"]  = {int(k): v for k, v in s.get("n_buys_at", {}).items()}
                    s["n_sells_at"] = {int(k): v for k, v in s.get("n_sells_at", {}).items()}
            elif cache.get("schema_version") != CACHE_SCHEMA:
                print(f"Cache schema mismatch ({cache.get('schema_version')} vs {CACHE_SCHEMA}) — re-scanning")
        except Exception as e:
            print(f"Cache load failed: {e}")

    if not summaries:
        # Resolve block range
        print("Resolving block boundaries...")
        from_block = block_from_ts(rpc, start_ts) + 1
        to_block   = block_from_ts(rpc, end_ts)
        print(f"  blocks: [{from_block}..{to_block}]  ({to_block-from_block+1} blocks)")

        # Get block timestamps (sampled)
        block_times = get_block_times(rpc, from_block, to_block, sample_every=500)

        print("\nScanning events...")
        t0 = time.time()
        events = scan_events_bulk(rpc, from_block, to_block)
        print(f"  Events: {len(events)}  scan_time={time.time()-t0:.0f}s")

        print("\nBuilding per-token summaries...")
        t1 = time.time()
        summaries = build_token_summaries(events, block_times)
        print(f"  Tokens: {len(summaries)}  build_time={time.time()-t1:.0f}s")

        # Save cache
        with open(args.cache, "w") as f:
            json.dump({
                "schema_version": CACHE_SCHEMA,
                "start_ts": start_ts, "end_ts": end_ts,
                "summaries": summaries,
            }, f)
        print(f"Cache saved: {args.cache}")

    # Group by day
    by_day = defaultdict(list)
    for s in summaries:
        if s["create_day_jst"]:
            by_day[s["create_day_jst"]].append(s)
    print(f"\nDays with data: {min(by_day)} → {max(by_day)}  ({len(by_day)} days)")

    # Walk forward
    print(f"\n{'day':<12} {'pool':<10} {'eligible':<9} {'cands':>5} {'entered':>7} "
          f"{'wins':>5} {'win%':>6} {'day_pnl$':>9} {'cum_pnl$':>9}")
    print("-" * 92)

    cum_pnl_bnb = 0.0
    cum_pnl_usd = 0.0
    cum_trades  = cum_wins = 0
    dev_appearances = Counter()
    daily_logs = []

    # Live blacklist (rolling per-dev stats across the walk-forward)
    dev_stats = defaultdict(lambda: {"n": 0, "wins": 0, "pnl_bnb": 0.0})
    blacklist: set = set()

    def _update_blacklist():
        if args.no_blacklist:
            return
        for dev, s in dev_stats.items():
            if s["n"] < BLACKLIST_MIN_TRADES: continue
            win = s["wins"] / s["n"]
            avg = s["pnl_bnb"] / s["n"]
            if win < BLACKLIST_MAX_WIN_RATE or avg < BLACKLIST_MAX_AVG_PNL:
                blacklist.add(dev)

    current = frm
    while current <= to:
        train_end = current - timedelta(days=1)
        train_start = train_end - timedelta(days=4)  # inclusive = 5 days
        train = []
        for i in range(5):
            d = (train_start + timedelta(days=i)).isoformat()
            train.extend(by_day.get(d, []))
        if len(train) < 50:
            current += timedelta(days=1); continue

        dev_scores = compute_dev_scores(train)
        # KOL weights from training window
        kol_weights = {}
        kol_rows = [r for r in train if r["has_kol"]]
        all_pm = [r["peak_mult"] for r in kol_rows]
        overall_med = median(all_pm) if all_pm else 2.0
        by_kol = defaultdict(list)
        for r in kol_rows: by_kol[r["kol"]].append(r["peak_mult"])
        for kol, pms in by_kol.items():
            if len(pms) < MIN_KOL_WEIGHT_N: kol_weights[kol] = 1.0
            else: kol_weights[kol] = median(pms) / overall_med if overall_med else 1.0
        # Pair scores from training window (for IMPROVEMENT #2)
        from collections import Counter as _Cnt
        by_pair_pm = defaultdict(list)
        for r in kol_rows:
            by_pair_pm[(r["dev_name"], r["kol"])].append(r["peak_mult"])
        pair_scores = {}
        for (dev, kol), pms in by_pair_pm.items():
            n = len(pms)
            obs = median(pms)
            dev_med = dev_scores.get(dev, {}).get("med_pm", overall_med)
            kw = kol_weights.get(kol, 1.0)
            prior = dev_med * kw
            alpha = n / (n + 20)
            pair_scores[f"{dev}|{kol}"] = {
                "smoothed": alpha * obs + (1 - alpha) * prior,
            }

        eligible = {d: s for d, s in dev_scores.items()
                    if s["score"] >= args.min_dev_score and d not in blacklist}
        top = sorted(eligible.items(), key=lambda x: -x[1]["score"])
        for dev, _ in top: dev_appearances[dev] += 1

        test = by_day.get(current.isoformat(), [])
        # IMPROVEMENT #3: time-of-day-adjusted threshold per token (use create_ts hour)
        # Plus: bundle filter (#1) — skip tokens with coordinated wash buys at creation
        entered = []
        n_skipped_bundle = 0
        for r in test:
            if r["dev_name"] not in dev_scores: continue
            if r["dev_name"] in blacklist: continue
            if (not args.no_bundle
                    and r.get("bundle_buyers", 0) >= BUNDLE_MAX_NON_DEV):
                n_skipped_bundle += 1
                continue
            score = dev_scores[r["dev_name"]]["score"]
            jst_h = datetime.fromtimestamp(r["create_ts"], tz=UTC).astimezone(JST).hour \
                    if r.get("create_ts") else 12
            min_eff = adjusted_min_score(args.min_dev_score, jst_h, not args.no_tod)
            if score >= min_eff:
                entered.append(r)

        day_pnl_bnb = day_pnl_usd = 0.0
        day_trades = day_wins = 0
        for r in entered:
            exit_mcap, reason = simulate_exit(
                r, kol_weights, pair_scores,
                use_kol_w=not args.no_kol_weighting,
                use_pair=not args.no_pair_score,
                use_sell_ratio=not args.no_sell_ratio,
            )
            pnl = trade_pnl(r["entry_mcap"], exit_mcap)
            day_trades += 1
            day_pnl_bnb += pnl
            day_pnl_usd += pnl * 640
            if pnl > 0: day_wins += 1
            s = dev_stats[r["dev_name"]]
            s["n"] += 1; s["pnl_bnb"] += pnl
            if pnl > 0: s["wins"] += 1
        _update_blacklist()

        cum_pnl_bnb += day_pnl_bnb
        cum_pnl_usd += day_pnl_usd
        cum_trades  += day_trades
        cum_wins    += day_wins

        pool = len(dev_scores)
        pool_str = f"{len(eligible)}/{pool}"
        win_str = f"{100*day_wins/day_trades:>5.1f}%" if day_trades else "  n/a"
        print(f"{current.strftime('%Y-%m-%d')}   {pool_str:<10} {len(top):<9} "
              f"{len(test):>5} {day_trades:>7} {day_wins:>5} {win_str} "
              f"{day_pnl_usd:>+9.2f} {cum_pnl_usd:>+9.2f}")

        daily_logs.append({"day": current.isoformat(), "pool": pool, "eligible": len(eligible),
                            "entered": day_trades, "wins": day_wins,
                            "top_devs": [d for d, _ in top]})

        current += timedelta(days=1)

    print("-" * 92)
    print(f"CUM       trades={cum_trades}  wins={cum_wins}  "
          f"win%={100*cum_wins/cum_trades if cum_trades else 0:.1f}%  "
          f"cum_pnl=${cum_pnl_usd:+.2f} ({cum_pnl_bnb:+.3f} BNB)")

    profitable_days = [d for d in daily_logs if d["entered"] > 0]
    if profitable_days:
        print(f"\nUnique devs appearing as eligible across period: {len(dev_appearances)}")
        print(f"Top-20 most consistent eligible devs:")
        for dev, n in dev_appearances.most_common(20):
            print(f"  {dev:<6} {n:>3}/{len(profitable_days)} days ({100*n/len(profitable_days):.0f}%)")


if __name__ == "__main__":
    main()
