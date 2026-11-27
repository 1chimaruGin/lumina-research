#!/usr/bin/env python3
"""
track15_D_month_backtest.py — backtest copying D this month.

Pipeline:
  Phase A: scan PROXY_MANAGER PURCHASE events for last ~29 days (May 2026
           rolling). Filter to D's real buys (account=D, quote_in>0).
  Phase B: per (token, D_buy_block), scan PROXY_MANAGER PURCHASE+SALE
           events in [D_buy_block, D_buy_block + MAX_HOLD_BLK] using
           one RPC call per (merged) window. Also captures D's sells.
  Phase C: simulate two exit strategies per trade:
             A) Mirror D's sell — exit +1 block after D's first SALE
                on this token (timeout: last event in window).
             B) Adaptive trail (D-Kelly): arm at +20%, trail 10% from
                peak, hard SL -30%, max-hold MAX_HOLD_BLK.
           Entry: first event with block > D_buy_block AND mcap >= $2k.
           Skip if entry mcap < $2k.
  Phase D: aggregate, print, write CSV.

Sizing: 0.03 BNB fixed (matches D-kelly memory).
Costs:  1% fee/side + size-aware slippage + gas.
Quote-aware (BNB / USD1).
"""
import csv, json, time, threading, urllib.request, urllib.error
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from itertools import count
from pathlib import Path

# ── Config ────────────────────────────────────────────────────────────────
D_WALLET     = "0x2ce9d43d1cba6ae31d7f07bfe0098dfa2d833373"
PROXY        = "0x5c952063c7fc8610ffdb798152d69f0b9550762b"
TOPIC_BUY    = "0x7db52723a3b2cdd6164364b3b766e65e540d7be48ffa89582956d8eaebe62942"
TOPIC_SALE   = "0x0a5575b3648bae2210cee56bf33254cc1ddfbc7bf637c0af2ac18b14fb1bae19"

BLOCKS_DAY   = 192_000
BLOCKS_WIN   = 29 * BLOCKS_DAY   # ~29 days
CHUNK_A      = 10_000            # PURCHASE scan
WIN_HOLD     = 4_000             # max-hold (~30min) AND per-trade event scan window
WORKERS      = 6
MIN_PER_ENDPOINT_INTERVAL = 0.5

# Mcap + economics
BNB_USD            = 640.0
TOTAL_SUPPLY       = 1_000_000_000
POS_SIZE_BNB       = 0.03
FEE_PER_SIDE       = 0.01
GAS_BNB            = 0.00056
MIN_ENTRY_MCAP_USD = 2_000.0     # user's >$2k gate

# Adaptive trail (D-Kelly: matches project_d_kelly_adaptive memory)
ARM_PCT     = 0.20
TRAIL_PCT   = 0.10
HARD_SL_PCT = 0.30

# Quote-detect heuristics
BNB_MAX_REASONABLE  = 0.05
USD1_MIN_REASONABLE = 100.0

OUT_CSV = Path("/home/kyi/LuminaV2/onchain/research/2026-05-29_D_month_backtest.csv")
OUT_MD  = Path("/home/kyi/LuminaV2/onchain/research/2026-05-29_D_month_backtest.md")

RPC_URLS_PRIMARY = [
    "https://nodes.mewapi.io/rpc/bsc",
    "https://bsc.lava.build",
]
RPC_URLS_FALLBACK = [
    "https://bsc.drpc.org",
    "https://bnb.api.onfinality.io/public",
]
ALL_RPCS = RPC_URLS_PRIMARY + RPC_URLS_FALLBACK

# ── RPC helpers ──────────────────────────────────────────────────────────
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
    """data: 0=token, 1=actor, 3=tokens_out, 4=quote_in."""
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

# ── Mcap + economics ─────────────────────────────────────────────────────
def mcap_usd(qi_raw, to_raw, is_bnb):
    if to_raw <= 0: return 0.0
    m = (qi_raw / to_raw) * TOTAL_SUPPLY
    return m * BNB_USD if is_bnb else m

def detect_is_bnb(events):
    """True if BNB-quoted, False if USD1-quoted."""
    vals = [e["qi"]/1e18 for e in events if e["qi"] > 0]
    if not vals: return True
    if min(vals) <= BNB_MAX_REASONABLE: return True
    if max(vals) >= USD1_MIN_REASONABLE: return False
    return True

def slip(size_bnb, mcap_usd):
    if mcap_usd <= 0: return 0.5
    return min(0.5, size_bnb / (mcap_usd / BNB_USD))

def pnl_usd(entry_mcap, exit_mcap, size_bnb=POS_SIZE_BNB):
    if entry_mcap <= 0 or exit_mcap <= 0 or size_bnb <= 0: return 0.0
    si, so = slip(size_bnb, entry_mcap), slip(size_bnb, exit_mcap)
    g = exit_mcap / entry_mcap
    net = g * (1 - FEE_PER_SIDE - si) * (1 - FEE_PER_SIDE - so)
    return (size_bnb * net - size_bnb - GAS_BNB) * BNB_USD

# ── Strategies ───────────────────────────────────────────────────────────
def sim_mirror_d_sell(post_events, d_sell_blocks, entry_mcap, is_bnb):
    """Exit at the first event > (first d_sell_block after entry).
       If no d sell -> exit at last event in window (timeout).
       'post_events' is already sorted by (block, logix)."""
    first_d_sell = None
    for blk in sorted(d_sell_blocks):
        if blk > entry_mcap_block_holder["entry_blk"]:
            first_d_sell = blk; break
    last_mcap = entry_mcap
    last_blk  = None
    for ev in post_events:
        m = mcap_usd(ev["qi"], ev["to"], is_bnb)
        if m <= 0: continue
        if m > entry_mcap * 50 and ev["qi"] < 1e15: continue   # spam guard
        last_mcap = m; last_blk = ev["blk"]
        if first_d_sell is not None and ev["blk"] > first_d_sell:
            return pnl_usd(entry_mcap, m), "mirror_d_sell+1", ev["blk"]
    return pnl_usd(entry_mcap, last_mcap), ("no_d_sell_timeout" if first_d_sell is None else "d_sell_late_timeout"), last_blk

def sim_adaptive_trail(post_events, entry_mcap, is_bnb):
    """Arm at +ARM_PCT, trail TRAIL_PCT from peak, hard SL HARD_SL_PCT.
       Capped by length of post_events list (≤ MAX_HOLD_BLK relative to entry)."""
    sl_thresh  = entry_mcap * (1 - HARD_SL_PCT)
    arm_thresh = entry_mcap * (1 + ARM_PCT)
    armed = False
    peak  = entry_mcap
    last_mcap = entry_mcap
    last_blk  = None
    for ev in post_events:
        m = mcap_usd(ev["qi"], ev["to"], is_bnb)
        if m <= 0: continue
        if m > entry_mcap * 50 and ev["qi"] < 1e15: continue
        last_mcap = m; last_blk = ev["blk"]
        if m > peak: peak = m
        if not armed and peak >= arm_thresh:
            armed = True
        if m <= sl_thresh:
            return pnl_usd(entry_mcap, m), "hard_sl", ev["blk"]
        if armed and m <= peak * (1 - TRAIL_PCT):
            return pnl_usd(entry_mcap, m), "trail", ev["blk"]
    return pnl_usd(entry_mcap, last_mcap), "timeout", last_blk

# We use a small holder dict for the entry block needed by mirror_d_sell
entry_mcap_block_holder = {"entry_blk": 0}

# ── Main ─────────────────────────────────────────────────────────────────
def main():
    cur = int(rpc("eth_blockNumber", []), 16)
    fb_a = cur - BLOCKS_WIN
    print(f"[1] cur block: {cur:,}   29d window: {fb_a:,} → {cur:,}")

    # PHASE A: PURCHASE scan for last 29d, in-memory filter to D's real buys
    print(f"[2] scanning PURCHASE 29d (chunk={CHUNK_A:,}, workers={WORKERS})…")
    t0 = time.time()
    chunks = list(chunked(fb_a, cur, CHUNK_A))
    d_buys = []
    total_scanned = 0; err1 = 0
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futs = {pool.submit(get_logs, PROXY, [TOPIC_BUY], lo, hi): (lo,hi) for lo,hi in chunks}
        done = 0
        for fut in as_completed(futs):
            lo,hi = futs[fut]
            try: logs = fut.result()
            except Exception as e:
                print(f"  [ERR] {lo}-{hi}: {e}"); err1 += 1; continue
            total_scanned += len(logs)
            for lg in logs:
                p = parse_swap(lg, True)
                if not p: continue
                if p["actor"] != D_WALLET: continue
                if p["qi"] <= 0: continue
                d_buys.append(p)
            done += 1
            if done % 20 == 0:
                print(f"  {done}/{len(chunks)}  scanned={total_scanned:,}  D_buys={len(d_buys):,}  ({time.time()-t0:.0f}s)", flush=True)
    print(f"  done. scanned={total_scanned:,}  D's real buys={len(d_buys):,}  err={err1}  ({time.time()-t0:.0f}s)")
    if not d_buys:
        print("No D buys. Exit."); return

    # PHASE B: per-buy targeted scan of [bb, bb+WIN_HOLD]
    print(f"[3] per-buy event scan (WIN_HOLD={WIN_HOLD}blk, workers={WORKERS})…")
    t1 = time.time()

    # Build merged scan-window list to dedup overlaps
    win_intervals = sorted([(b["blk"], b["blk"]+WIN_HOLD) for b in d_buys])
    merged = []
    for lo,hi in win_intervals:
        if merged and lo <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], hi))
        else:
            merged.append((lo, hi))
    # Split merged intervals into ≤10k chunks (RPC max)
    chunks_b = []
    for lo,hi in merged:
        for clo, chi in chunked(lo, hi, 10_000):
            chunks_b.append((clo, chi))
    print(f"  {len(d_buys)} D buys → {len(merged)} merged windows → {len(chunks_b)} RPC chunks")

    all_events = defaultdict(list)  # token -> list of events
    d_sells_by_tok = defaultdict(list)
    err2 = 0; events_scanned = 0; events_kept = 0
    target_tokens = {b["token"] for b in d_buys}

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        # Pull both PURCHASE and SALE topics in one call (OR topic0)
        futs = {pool.submit(get_logs, PROXY, [[TOPIC_BUY, TOPIC_SALE]], lo, hi): (lo,hi) for lo,hi in chunks_b}
        done = 0
        for fut in as_completed(futs):
            lo,hi = futs[fut]
            try: logs = fut.result()
            except Exception as e:
                print(f"  [ERR] {lo}-{hi}: {e}"); err2 += 1; continue
            events_scanned += len(logs)
            for lg in logs:
                top0 = lg["topics"][0].lower()
                is_buy = (top0 == TOPIC_BUY)
                p = parse_swap(lg, is_buy)
                if not p: continue
                if p["token"] not in target_tokens: continue
                all_events[p["token"]].append(p)
                events_kept += 1
                if p["actor"] == D_WALLET and not is_buy:
                    d_sells_by_tok[p["token"]].append(p["blk"])
            done += 1
            if done % 20 == 0:
                print(f"  {done}/{len(chunks_b)}  scanned={events_scanned:,}  kept={events_kept:,}  ({time.time()-t1:.0f}s)", flush=True)
    print(f"  done. scanned={events_scanned:,}  kept={events_kept:,}  err={err2}  ({time.time()-t1:.0f}s)")

    # PHASE C: simulate
    print(f"[4] simulating…")
    trades = []
    skipped_low_mcap = 0
    skipped_no_post  = 0
    for b in d_buys:
        tok = b["token"]
        bb  = b["blk"]
        evs = sorted(all_events.get(tok, []), key=lambda x: (x["blk"], x["logix"]))
        # Detect quote
        is_bnb = detect_is_bnb(evs if evs else [b])
        # Find entry: first event with blk > bb and mcap >= $2k
        entry = None
        post  = []
        for ev in evs:
            if ev["blk"] <= bb: continue
            if ev["blk"] - bb > WIN_HOLD: break
            m = mcap_usd(ev["qi"], ev["to"], is_bnb)
            if entry is None:
                if m >= MIN_ENTRY_MCAP_USD:
                    entry = (ev, m)
                    continue
                else:
                    # First post-D event below $2k → skip this trade entirely
                    break
            post.append(ev)
        if entry is None:
            if not any(ev["blk"] > bb for ev in evs):
                skipped_no_post += 1
            else:
                skipped_low_mcap += 1
            continue
        entry_ev, entry_mcap = entry
        entry_mcap_block_holder["entry_blk"] = entry_ev["blk"]

        # Strategy A: mirror D's sell
        pnl_a, reason_a, exit_blk_a = sim_mirror_d_sell(post, d_sells_by_tok.get(tok, []), entry_mcap, is_bnb)
        # Strategy B: adaptive trail
        pnl_b, reason_b, exit_blk_b = sim_adaptive_trail(post, entry_mcap, is_bnb)

        trades.append({
            "token": tok,
            "is_bnb": int(is_bnb),
            "d_buy_block": bb,
            "entry_block": entry_ev["blk"],
            "entry_mcap": round(entry_mcap, 2),
            "d_sold_in_window": int(any(s for s in d_sells_by_tok.get(tok, []) if s > entry_ev["blk"] and s - bb <= WIN_HOLD)),
            "pnl_mirror_usd":   round(pnl_a, 2),
            "exit_reason_mirror": reason_a,
            "pnl_adaptive_usd": round(pnl_b, 2),
            "exit_reason_adaptive": reason_b,
        })

    n = len(trades)
    n_skip = skipped_low_mcap + skipped_no_post
    print(f"  {n} trades simulated  (skipped: {skipped_low_mcap} low_mcap, {skipped_no_post} no_post_event)")

    if n == 0:
        print("No simulatable trades. Exit."); return

    def stats(key):
        vals = [t[key] for t in trades]
        tot  = sum(vals); wins = sum(1 for v in vals if v > 0)
        return tot, wins/n*100, tot/n, max(vals), min(vals)

    tot_a, win_a, avg_a, max_a, min_a = stats("pnl_mirror_usd")
    tot_b, win_b, avg_b, max_b, min_b = stats("pnl_adaptive_usd")

    print(f"\n=== RESULTS (sample {n} trades, sizing 0.03 BNB, 29d window) ===")
    print(f"  Strategy A — mirror D's sell+1 (or timeout):")
    print(f"    total ${tot_a:+,.2f}   $/trade ${avg_a:+,.2f}   win {win_a:.1f}%   best ${max_a:+,.2f}  worst ${min_a:+,.2f}")
    print(f"  Strategy B — adaptive trail (arm+20%/trail10%/SL-30%):")
    print(f"    total ${tot_b:+,.2f}   $/trade ${avg_b:+,.2f}   win {win_b:.1f}%   best ${max_b:+,.2f}  worst ${min_b:+,.2f}")

    # write CSV
    with open(OUT_CSV, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(trades[0].keys()))
        w.writeheader()
        for t in trades: w.writerow(t)
    # write MD
    span_days = round(BLOCKS_WIN / BLOCKS_DAY, 1)
    md = [
        f"# D-copy backtest, this month (2026-05-29)\n",
        f"Window: last {span_days} days. {n} simulatable trades (skipped {skipped_low_mcap} low_mcap, {skipped_no_post} no_post_event).",
        f"Entry: first event after D's buy with mcap ≥ \\${MIN_ENTRY_MCAP_USD:,.0f}. Sizing: {POS_SIZE_BNB} BNB.",
        f"Costs: {int(FEE_PER_SIDE*100)}% fee/side + size-aware slip + {GAS_BNB} BNB gas.\n",
        "## Strategy comparison\n",
        "| Strategy | Total | $/trade | Win % | Best | Worst |",
        "|---|---|---|---|---|---|",
        f"| **A — Mirror D's sell+1 (or timeout)** | ${tot_a:+,.0f} | ${avg_a:+,.2f} | {win_a:.1f}% | ${max_a:+,.0f} | ${min_a:+,.0f} |",
        f"| **B — Adaptive trail (arm+{int(ARM_PCT*100)}%/trail{int(TRAIL_PCT*100)}%/SL-{int(HARD_SL_PCT*100)}%)** | ${tot_b:+,.0f} | ${avg_b:+,.2f} | {win_b:.1f}% | ${max_b:+,.0f} | ${min_b:+,.0f} |",
        "",
        f"Daily backtest at this sizing (over ~{span_days}d):",
        f"- Mirror:   **${tot_a/span_days:+,.2f}/day**",
        f"- Adaptive: **${tot_b/span_days:+,.2f}/day**",
    ]
    OUT_MD.write_text("\n".join(md))
    print(f"\nCSV: {OUT_CSV}")
    print(f"MD : {OUT_MD}")


if __name__ == "__main__":
    main()
