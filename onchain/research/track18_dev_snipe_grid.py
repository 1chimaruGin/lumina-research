#!/usr/bin/env python3
"""
track18_dev_snipe_grid.py — backtest sniping the top 10 devs that D bought
from this week, and sweep adaptive-trail parameters to find optimal config.

Strategy: enter at +1 block after token CREATION (= first event with block
> create_block, no entry-mcap gate). Adaptive trail with parameter sweep:
  ARM_PCT   ∈ [0.10, 0.15, 0.20, 0.30, 0.50, 1.00, 2.00]
  TRAIL_PCT ∈ [0.05, 0.07, 0.10, 0.15, 0.20, 0.30]
  HARD_SL   ∈ [0.30, 0.40, 0.50, 0.70]
  HOLD_BLK  ∈ [500, 1000, 2000, 4000, 8000]

Sizing: 0.0271 BNB. Costs: 1% fee/side + size-aware slip + gas.
Quote-aware (BNB vs USD1).

Pipeline:
  A. Scan TokenCreate events 29d, keep only tokens whose creator is in the
     top-10 D-bought devs list.
  B. Per qualifying token, fetch PURCHASE+SALE events in
     [create_block, create_block + MAX_HOLD_CEIL].
  C. For each (arm, trail, sl, hold) combo, simulate every trade.
  D. Output: top 20 configs by $/day, per-dev best, recommendation.

Output:
  research/2026-06-01_dev_snipe_grid.csv  (param grid scores)
  research/2026-06-01_dev_snipe_grid.md   (recommendation summary)
  research/2026-06-01_dev_snipe_trades.csv  (best-config per-trade detail)
  research/2026-06-01_dev_snipe_raw.pkl   (raw events cache, reusable)
"""
import csv, json, pickle, time, threading, urllib.request, urllib.error
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from itertools import count
from pathlib import Path

# ── Config ────────────────────────────────────────────────────────────────
# 9 Good+Best devs from user's manually-labeled enrich CSV (sus excluded)
TOP10_DEVS = [
    "0x7afef28b233ad396528b278073ce61e425e1a836",  # Good
    "0x8b70c3021ddb295cab6359d0fc9442612265b4d6",  # Good
    "0x271c01063f1c978dbacc45b54ba4403c97b0d675",  # Good
    "0x54e8993ffa39026bf292398535925b0a43bb55a7",  # Good
    "0x7eaf232fff53499fd3ead3c93924671b149e4837",  # Good
    "0x8d198129cedf16d2ee5ab476b789c51158def1e7",  # Good
    "0x39a0e0b276f14e9bc1f8d00603ee3c0669c54538",  # Good
    "0xe881f671b1ede86d4a8e3315ce13b77257ec7525",  # Best
    "0x2812fcab8046acf310bf5349e0f1d0ac79ac9dbf",  # Good
]

PROXY        = "0x5c952063c7fc8610ffdb798152d69f0b9550762b"
TOPIC_CREATE = "0x396d5e902b675b032348d3d2e9517ee8f0c4a926603fbc075d3d282ff00cad20"
TOPIC_BUY    = "0x7db52723a3b2cdd6164364b3b766e65e540d7be48ffa89582956d8eaebe62942"
TOPIC_SALE   = "0x0a5575b3648bae2210cee56bf33254cc1ddfbc7bf637c0af2ac18b14fb1bae19"

BLOCKS_DAY     = 192_000
BLOCKS_WIN     = 29 * BLOCKS_DAY
CHUNK          = 10_000
MAX_HOLD_CEIL  = 8_000     # always pull up to here so we can sim any HOLD ≤ this
WORKERS        = 6
MIN_PER_ENDPOINT_INTERVAL = 0.5

BNB_USD            = 640.0
TOTAL_SUPPLY       = 1_000_000_000
POS_SIZE_BNB       = 0.0271
FEE_PER_SIDE       = 0.01
GAS_BNB            = 0.00056

BNB_MAX_REASONABLE  = 0.05
USD1_MIN_REASONABLE = 100.0

# Parameter grid
ARM_GRID   = [0.10, 0.15, 0.20, 0.30, 0.50, 1.00, 2.00]
TRAIL_GRID = [0.05, 0.07, 0.10, 0.15, 0.20, 0.30]
SL_GRID    = [0.30, 0.40, 0.50, 0.70]
HOLD_GRID  = [500, 1000, 2000, 4000, 8000]

OUT_GRID_CSV  = Path("/home/kyi/LuminaV2/onchain/research/2026-06-01_dev_snipe_grid.csv")
OUT_MD        = Path("/home/kyi/LuminaV2/onchain/research/2026-06-01_dev_snipe_grid.md")
OUT_TRADES    = Path("/home/kyi/LuminaV2/onchain/research/2026-06-01_dev_snipe_trades.csv")
CACHE_PKL     = Path("/home/kyi/LuminaV2/onchain/research/2026-06-01_dev_snipe_raw.pkl")

RPC_URLS_PRIMARY = [
    "https://nodes.mewapi.io/rpc/bsc",
    "https://bsc.lava.build",
]
RPC_URLS_FALLBACK = [
    "https://bsc.drpc.org",
    "https://bnb.api.onfinality.io/public",
]
ALL_RPCS = RPC_URLS_PRIMARY + RPC_URLS_FALLBACK

# ── RPC plumbing (same as track15-17) ────────────────────────────────────
_id = count(1)
_ep_locks = {u: threading.Lock() for u in ALL_RPCS}
_ep_next  = {u: 0.0 for u in ALL_RPCS}
_rr_lock  = threading.Lock()
_rr_idx   = [0]

def _next_endpoint():
    with _rr_lock:
        u = RPC_URLS_PRIMARY[_rr_idx[0] % len(RPC_URLS_PRIMARY)]
        _rr_idx[0] += 1
        return u

def _pace_endpoint(url):
    with _ep_locks[url]:
        now = time.time()
        wait = _ep_next[url] - now
        if wait > 0: time.sleep(wait)
        _ep_next[url] = max(now, _ep_next[url]) + MIN_PER_ENDPOINT_INTERVAL

def rpc(method, params, timeout=90):
    body = json.dumps({"jsonrpc":"2.0","id":next(_id),"method":method,"params":params}).encode()
    last = None
    attempt_urls = (RPC_URLS_PRIMARY * 6 + RPC_URLS_FALLBACK * 3)[:20]
    for attempt, url in enumerate(attempt_urls):
        if attempt == 0: url = _next_endpoint()
        _pace_endpoint(url)
        req = urllib.request.Request(url, data=body, headers={
            "Content-Type":"application/json", "User-Agent":"Mozilla/5.0",
        })
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                d = json.loads(r.read())
                if "error" in d:
                    msg = str(d["error"]).lower()
                    if "too many" in msg or "rate" in msg or "limit" in msg or "pruned" in msg:
                        with _ep_locks[url]: _ep_next[url] += 2.0
                        continue
                    raise RuntimeError(str(d["error"]))
                return d["result"]
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (429, 408, 502, 503, 504):
                with _ep_locks[url]: _ep_next[url] += 2.0
                continue
            if attempt < len(attempt_urls)-1: continue
            raise
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            last = e
            with _ep_locks[url]: _ep_next[url] += 1.0
            continue
        except Exception as e:
            last = e
            if attempt < len(attempt_urls)-1: continue
            raise
    raise RuntimeError(f"rpc failed after retries: {last}")

def get_logs(addr, topics, fb, tb):
    return rpc("eth_getLogs", [{
        "address": addr, "topics": topics,
        "fromBlock": hex(fb), "toBlock": hex(tb),
    }])

def chunked(fb, tb, sz):
    while fb <= tb:
        nxt = min(fb + sz - 1, tb); yield (fb, nxt); fb = nxt + 1

def _w(d, i): return d[i*64:(i+1)*64]

def parse_swap(log, is_buy_topic):
    d = log.get("data","").removeprefix("0x")
    if len(d) < 8*64: return None
    return {
        "token":  "0x" + _w(d,0)[24:].lower(),
        "actor":  "0x" + _w(d,1)[24:].lower(),
        "qi":     int(_w(d,4), 16),
        "to":     int(_w(d,3), 16),
        "blk":    int(log["blockNumber"], 16),
        "logix":  int(log.get("logIndex","0x0"), 16),
        "is_buy": 1 if is_buy_topic else 0,
    }

def parse_create(log):
    d = log.get("data","").removeprefix("0x")
    if len(d) < 128: return None
    return {
        "creator": "0x" + _w(d,0)[24:].lower(),
        "token":   "0x" + _w(d,1)[24:].lower(),
        "blk":     int(log["blockNumber"], 16),
    }

def mcap_usd(qi, to, is_bnb):
    if to <= 0: return 0.0
    m = (qi / to) * TOTAL_SUPPLY
    return m * BNB_USD if is_bnb else m

def detect_is_bnb(events):
    vals = [e["qi"]/1e18 for e in events if e["qi"] > 0]
    if not vals: return True
    if min(vals) <= BNB_MAX_REASONABLE: return True
    if max(vals) >= USD1_MIN_REASONABLE: return False
    return True

def slip(size_bnb, mcap):
    if mcap <= 0: return 0.5
    return min(0.5, size_bnb / (mcap / BNB_USD))

def pnl_usd(entry_mcap, exit_mcap, size_bnb=POS_SIZE_BNB):
    if entry_mcap <= 0 or exit_mcap <= 0 or size_bnb <= 0: return 0.0
    si, so = slip(size_bnb, entry_mcap), slip(size_bnb, exit_mcap)
    g = exit_mcap / entry_mcap
    net = g * (1 - FEE_PER_SIDE - si) * (1 - FEE_PER_SIDE - so)
    return (size_bnb * net - size_bnb - GAS_BNB) * BNB_USD

# ── Strategy: adaptive trail with parameters ─────────────────────────────
def sim_trail(post, entry_mcap, is_bnb, arm_pct, trail_pct, sl_pct, hold_blk, entry_blk):
    sl_thresh  = entry_mcap * (1 - sl_pct)
    arm_thresh = entry_mcap * (1 + arm_pct)
    armed = False; peak = entry_mcap; last_mcap = entry_mcap
    for ev in post:
        if ev["blk"] - entry_blk > hold_blk: break
        m = mcap_usd(ev["qi"], ev["to"], is_bnb)
        if m <= 0: continue
        if m > entry_mcap * 50 and ev["qi"] < 1e15: continue
        last_mcap = m
        if m > peak: peak = m
        if not armed and peak >= arm_thresh: armed = True
        if m <= sl_thresh:                          return pnl_usd(entry_mcap, m)
        if armed and m <= peak * (1 - trail_pct):   return pnl_usd(entry_mcap, m)
    return pnl_usd(entry_mcap, last_mcap)

# ── Scan: Phase A (TokenCreate) + Phase B (PURCHASE+SALE per token) ──────
def scan_all():
    cur = int(rpc("eth_blockNumber", []), 16)
    fb_a = cur - BLOCKS_WIN
    print(f"[1] cur block: {cur:,}  29d window: {fb_a:,} → {cur:,}")
    dev_set = set(TOP10_DEVS)

    print(f"[2] scanning TokenCreate 29d (chunk={CHUNK:,}, workers={WORKERS})…")
    t0 = time.time()
    chunks = list(chunked(fb_a, cur, CHUNK))
    qual = {}  # token -> (creator, create_block)
    err1 = 0
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futs = {pool.submit(get_logs, PROXY, [TOPIC_CREATE], lo, hi): (lo,hi) for lo,hi in chunks}
        done = 0
        for fut in as_completed(futs):
            lo,hi = futs[fut]
            try: logs = fut.result()
            except Exception as e:
                print(f"  [ERR] {lo}-{hi}: {e}"); err1 += 1; continue
            for lg in logs:
                p = parse_create(lg)
                if not p: continue
                if p["creator"] not in dev_set: continue
                qual[p["token"]] = (p["creator"], p["blk"])
            done += 1
            if done % 30 == 0:
                print(f"  {done}/{len(chunks)}  qualifying={len(qual):,}  ({time.time()-t0:.0f}s)", flush=True)
    print(f"  done. qualifying tokens={len(qual):,}  err={err1}  ({time.time()-t0:.0f}s)")

    if not qual: return [], {}, cur, fb_a

    # Phase B: per-token PURCHASE+SALE within [create_block, create_block+MAX_HOLD_CEIL]
    print(f"[3] per-token hold-window scan (HOLD_CEIL={MAX_HOLD_CEIL})…")
    t1 = time.time()
    intervals = sorted([(b, b+MAX_HOLD_CEIL) for (_,b) in qual.values()])
    merged = []
    for lo,hi in intervals:
        if merged and lo <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], hi))
        else:
            merged.append((lo, hi))
    chunks_b = []
    for lo,hi in merged:
        for clo,chi in chunked(lo, hi, 10_000):
            chunks_b.append((clo, chi))
    print(f"  {len(qual)} tokens → {len(merged)} windows → {len(chunks_b)} chunks")

    target_tokens = set(qual.keys())
    all_events = defaultdict(list)
    err2 = 0; n_scan = 0; n_kept = 0
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futs = {pool.submit(get_logs, PROXY, [[TOPIC_BUY, TOPIC_SALE]], lo, hi): (lo,hi) for lo,hi in chunks_b}
        done = 0
        for fut in as_completed(futs):
            lo,hi = futs[fut]
            try: logs = fut.result()
            except Exception as e:
                print(f"  [ERR] {lo}-{hi}: {e}"); err2 += 1; continue
            n_scan += len(logs)
            for lg in logs:
                is_buy = (lg["topics"][0].lower() == TOPIC_BUY)
                p = parse_swap(lg, is_buy)
                if not p or p["token"] not in target_tokens: continue
                all_events[p["token"]].append(p)
                n_kept += 1
            done += 1
            if done % 30 == 0:
                print(f"  {done}/{len(chunks_b)}  scanned={n_scan:,}  kept={n_kept:,}  ({time.time()-t1:.0f}s)", flush=True)
    print(f"  done. kept={n_kept:,}  err={err2}  ({time.time()-t1:.0f}s)")

    return qual, dict(all_events), cur, fb_a

# ── Build trade list (entry data only — exit is parameter-dependent) ─────
def build_trades(qual, all_events):
    """For each token, find entry event (+1 block after create) and the
       full post-entry event list. Return list of dicts."""
    trades = []
    for tok, (creator, cb) in qual.items():
        evs = sorted(all_events.get(tok, []), key=lambda x: (x["blk"], x["logix"]))
        if not evs: continue
        is_bnb = detect_is_bnb(evs)
        # entry: first event with blk > cb
        entry_ev = next((ev for ev in evs if ev["blk"] > cb and ev["blk"] - cb <= MAX_HOLD_CEIL), None)
        if entry_ev is None: continue
        entry_mcap = mcap_usd(entry_ev["qi"], entry_ev["to"], is_bnb)
        if entry_mcap <= 0: continue
        # post-entry events
        post = [ev for ev in evs if ev["blk"] > entry_ev["blk"] and ev["blk"] - cb <= MAX_HOLD_CEIL]
        trades.append({
            "token": tok, "creator": creator,
            "create_block": cb, "entry_block": entry_ev["blk"],
            "entry_mcap": entry_mcap, "is_bnb": is_bnb,
            "post": post,
        })
    return trades

# ── Param grid sweep ─────────────────────────────────────────────────────
def sweep(trades):
    """Run every (arm, trail, sl, hold) combo on the trade set."""
    rows = []
    n = len(trades)
    for arm in ARM_GRID:
        for trail in TRAIL_GRID:
            for sl in SL_GRID:
                for hold in HOLD_GRID:
                    pnls = []
                    for tr in trades:
                        p = sim_trail(tr["post"], tr["entry_mcap"], tr["is_bnb"],
                                      arm, trail, sl, hold, tr["entry_block"])
                        pnls.append(p)
                    total = sum(pnls); wins = sum(1 for p in pnls if p > 0)
                    rows.append({
                        "arm": arm, "trail": trail, "sl": sl, "hold": hold,
                        "n": n, "total_usd": total,
                        "per_trade": total/n if n else 0,
                        "win_pct": (wins/n*100) if n else 0,
                    })
    return rows

# ── Per-dev best-config analysis ─────────────────────────────────────────
def per_dev_best(trades, best_combo):
    arm, trail, sl, hold = best_combo
    by_dev = defaultdict(list)
    for tr in trades:
        p = sim_trail(tr["post"], tr["entry_mcap"], tr["is_bnb"], arm, trail, sl, hold, tr["entry_block"])
        by_dev[tr["creator"]].append(p)
    return [(dev, len(pnls), sum(pnls), sum(pnls)/len(pnls), sum(1 for p in pnls if p > 0)/len(pnls)*100)
            for dev, pnls in by_dev.items()]

# ── Main ─────────────────────────────────────────────────────────────────
def main():
    if CACHE_PKL.exists():
        print(f"[0] cache found at {CACHE_PKL} — loading instead of re-scanning")
        with open(CACHE_PKL, "rb") as f:
            qual, all_events, cur, fb_a = pickle.load(f)
        print(f"  loaded {len(qual)} qualifying tokens, {sum(len(v) for v in all_events.values())} events")
    else:
        qual, all_events, cur, fb_a = scan_all()
        with open(CACHE_PKL, "wb") as f:
            pickle.dump((qual, all_events, cur, fb_a), f)
        print(f"  cached -> {CACHE_PKL}")

    print(f"\n[4] building trade list…")
    trades = build_trades(qual, all_events)
    print(f"  {len(trades)} simulatable trades from {len(qual)} tokens")
    if not trades:
        print("No trades."); return

    print(f"\n[5] running grid sweep ({len(ARM_GRID)*len(TRAIL_GRID)*len(SL_GRID)*len(HOLD_GRID)} combos)…")
    t0 = time.time()
    grid = sweep(trades)
    print(f"  done ({time.time()-t0:.1f}s)")

    span_days = round(BLOCKS_WIN / BLOCKS_DAY, 1)

    # Write full grid CSV
    grid.sort(key=lambda r: -r["total_usd"])
    with open(OUT_GRID_CSV, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["arm_pct","trail_pct","sl_pct","hold_blk","n_trades","total_usd","per_trade","win_pct","per_day"])
        for r in grid:
            w.writerow([r["arm"], r["trail"], r["sl"], r["hold"], r["n"],
                        f"{r['total_usd']:.2f}", f"{r['per_trade']:.3f}",
                        f"{r['win_pct']:.2f}", f"{r['total_usd']/span_days:.2f}"])
    print(f"\nGRID CSV: {OUT_GRID_CSV}")

    # Top 20
    print(f"\n=== TOP 20 ADAPTIVE-TRAIL CONFIGS (sample {len(trades)} trades, {POS_SIZE_BNB} BNB, {span_days}d) ===")
    print(f"{'arm':>6} {'trail':>6} {'SL':>5} {'hold':>5}  {'n':>5} {'total$':>10} {'$/tr':>8} {'win%':>6} {'$/day':>9}")
    print("-" * 80)
    for r in grid[:20]:
        print(f"{r['arm']:>5.2f} {r['trail']:>5.2f} {r['sl']:>4.2f} {r['hold']:>5}  {r['n']:>5} ${r['total_usd']:>8,.0f} ${r['per_trade']:>6.2f} {r['win_pct']:>5.1f}% ${r['total_usd']/span_days:>7,.2f}")

    best = grid[0]
    best_combo = (best["arm"], best["trail"], best["sl"], best["hold"])

    # D-Kelly reference (20/10/30/4000)
    ref = next((r for r in grid if abs(r["arm"]-0.20)<1e-6 and abs(r["trail"]-0.10)<1e-6 and abs(r["sl"]-0.30)<1e-6 and r["hold"]==4000), None)

    # Per-dev best config
    per_dev = per_dev_best(trades, best_combo)
    per_dev.sort(key=lambda x: -x[2])
    print(f"\n=== PER-DEV at BEST config arm={best['arm']:.2f}/trail={best['trail']:.2f}/SL={best['sl']:.2f}/hold={best['hold']} ===")
    print(f"{'dev':<44} {'n_toks':>7} {'total$':>10} {'$/tr':>8} {'win%':>6}")
    for dev, n_t, tot, avg, win in per_dev:
        print(f"{dev:<44} {n_t:>7} ${tot:>8,.0f} ${avg:>6.2f} {win:>5.1f}%")

    # Trades CSV at best config
    with open(OUT_TRADES, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["token","creator","create_block","entry_block","entry_mcap","pnl_usd"])
        for tr in trades:
            p = sim_trail(tr["post"], tr["entry_mcap"], tr["is_bnb"],
                          best["arm"], best["trail"], best["sl"], best["hold"], tr["entry_block"])
            w.writerow([tr["token"], tr["creator"], tr["create_block"], tr["entry_block"],
                        f"{tr['entry_mcap']:.2f}", f"{p:.4f}"])
    print(f"\nBEST-CONFIG TRADES CSV: {OUT_TRADES}")

    # MD summary
    md = [f"# Dev-snipe (top-10 D-bought devs) adaptive-trail grid sweep (2026-06-01)\n",
          f"Window: {span_days}d. Top-10 devs: {len(TOP10_DEVS)}.",
          f"Tokens created in window: {len(qual)}. Simulatable trades: {len(trades)}.",
          f"Strategy: enter at +1 block after token creation. Sizing: {POS_SIZE_BNB} BNB.",
          f"Costs: {int(FEE_PER_SIDE*100)}% fee/side + size-aware slip + {GAS_BNB} BNB gas.\n",
          "## Best config\n",
          f"**arm=+{int(best['arm']*100)}% / trail={int(best['trail']*100)}% / SL=-{int(best['sl']*100)}% / hold={best['hold']}blk**",
          f"- trades: {best['n']}",
          f"- total: ${best['total_usd']:+,.2f}",
          f"- $/trade: ${best['per_trade']:+,.2f}",
          f"- win rate: {best['win_pct']:.1f}%",
          f"- **$/day backtest: ${best['total_usd']/span_days:+,.2f}** at {POS_SIZE_BNB} BNB\n",
    ]
    if ref:
        md.append("## vs D-Kelly default (arm+20%/trail10%/SL-30%/hold4000)")
        md.append(f"- total: ${ref['total_usd']:+,.2f}  $/tr: ${ref['per_trade']:+,.2f}  win: {ref['win_pct']:.1f}%  **$/day: ${ref['total_usd']/span_days:+,.2f}**")
        gap = best['total_usd'] - ref['total_usd']
        md.append(f"- best beats default by ${gap:+,.2f} ({100*gap/max(1e-6, abs(ref['total_usd'])):+,.1f}%)\n")
    md.append("## Top 20 configs (sorted by total $)\n")
    md.append("| arm | trail | SL | hold | total | $/tr | win% | $/day |")
    md.append("|---|---|---|---|---|---|---|---|")
    for r in grid[:20]:
        md.append(f"| +{int(r['arm']*100)}% | {int(r['trail']*100)}% | -{int(r['sl']*100)}% | {r['hold']} | ${r['total_usd']:+,.0f} | ${r['per_trade']:+.2f} | {r['win_pct']:.1f}% | ${r['total_usd']/span_days:+,.2f} |")
    md.append("")
    md.append("## Per-dev breakdown at best config\n")
    md.append("| dev | n tokens | total $ | $/tr | win% |")
    md.append("|---|---|---|---|---|")
    for dev, n_t, tot, avg, win in per_dev:
        md.append(f"| `{dev}` | {n_t} | ${tot:+,.0f} | ${avg:+.2f} | {win:.1f}% |")
    OUT_MD.write_text("\n".join(md))
    print(f"MD: {OUT_MD}")


if __name__ == "__main__":
    main()
