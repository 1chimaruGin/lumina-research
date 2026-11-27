#!/usr/bin/env python3
"""
track16_D_entry_delay.py — same as track15 but compares entry delays
+1, +2, +3, +5, +10 blocks after D's buy, for BOTH exit strategies.

Question: how much does latency cost? If we land at +3 blocks (realistic
public-mempool slippage) instead of +1 (ideal), what's our PnL?

Pipeline:
  Phase A: same as track15 — scan 29d PURCHASE, get D's real buys.
  Phase B: same — per-buy hold-window event scan.
  Phase C: NEW — for each entry delay in DELAYS, find entry event
           (first event with blk >= D_buy_block + delay AND mcap >= $2k)
           and simulate Mirror + Adaptive exits.
  Phase D: print 5×2 grid; write CSV with per-trade per-delay PnL.

Output:
  research/2026-05-31_D_entry_delay.csv     (per-trade × per-delay PnL)
  research/2026-05-31_D_entry_delay.md      (summary grid)
  research/2026-05-31_D_raw_events.pkl      (raw events cache, reusable)
"""
import csv, json, pickle, time, threading, urllib.request, urllib.error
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
BLOCKS_WIN   = 29 * BLOCKS_DAY
CHUNK_A      = 10_000
WIN_HOLD     = 4_000
WORKERS      = 6
MIN_PER_ENDPOINT_INTERVAL = 0.5

BNB_USD            = 640.0
TOTAL_SUPPLY       = 1_000_000_000
POS_SIZE_BNB       = 0.03
FEE_PER_SIDE       = 0.01
GAS_BNB            = 0.00056
MIN_ENTRY_MCAP_USD = 2_000.0

ARM_PCT     = 0.20
TRAIL_PCT   = 0.10
HARD_SL_PCT = 0.30

BNB_MAX_REASONABLE  = 0.05
USD1_MIN_REASONABLE = 100.0

DELAYS = [1, 2, 3, 5, 10]     # block delays to test

OUT_CSV   = Path("/home/kyi/LuminaV2/onchain/research/2026-05-31_D_entry_delay.csv")
OUT_MD    = Path("/home/kyi/LuminaV2/onchain/research/2026-05-31_D_entry_delay.md")
CACHE_PKL = Path("/home/kyi/LuminaV2/onchain/research/2026-05-31_D_raw_events.pkl")

RPC_URLS_PRIMARY = [
    "https://nodes.mewapi.io/rpc/bsc",
    "https://bsc.lava.build",
]
RPC_URLS_FALLBACK = [
    "https://bsc.drpc.org",
    "https://bnb.api.onfinality.io/public",
]
ALL_RPCS = RPC_URLS_PRIMARY + RPC_URLS_FALLBACK

# ── RPC helpers (identical to track15) ───────────────────────────────────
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

def mcap_usd(qi_raw, to_raw, is_bnb):
    if to_raw <= 0: return 0.0
    m = (qi_raw / to_raw) * TOTAL_SUPPLY
    return m * BNB_USD if is_bnb else m

def detect_is_bnb(events):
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
def sim_mirror_d_sell(post_events, d_sell_blocks, entry_blk, entry_mcap, is_bnb):
    first_d_sell = next((s for s in sorted(d_sell_blocks) if s > entry_blk), None)
    last_mcap = entry_mcap
    for ev in post_events:
        m = mcap_usd(ev["qi"], ev["to"], is_bnb)
        if m <= 0: continue
        if m > entry_mcap * 50 and ev["qi"] < 1e15: continue
        last_mcap = m
        if first_d_sell is not None and ev["blk"] > first_d_sell:
            return pnl_usd(entry_mcap, m), "mirror_d_sell+1"
    return pnl_usd(entry_mcap, last_mcap), ("no_d_sell_timeout" if first_d_sell is None else "d_sell_late_timeout")

def sim_adaptive_trail(post_events, entry_mcap, is_bnb):
    sl_thresh  = entry_mcap * (1 - HARD_SL_PCT)
    arm_thresh = entry_mcap * (1 + ARM_PCT)
    armed = False
    peak  = entry_mcap
    last_mcap = entry_mcap
    for ev in post_events:
        m = mcap_usd(ev["qi"], ev["to"], is_bnb)
        if m <= 0: continue
        if m > entry_mcap * 50 and ev["qi"] < 1e15: continue
        last_mcap = m
        if m > peak: peak = m
        if not armed and peak >= arm_thresh:
            armed = True
        if m <= sl_thresh:
            return pnl_usd(entry_mcap, m), "hard_sl"
        if armed and m <= peak * (1 - TRAIL_PCT):
            return pnl_usd(entry_mcap, m), "trail"
    return pnl_usd(entry_mcap, last_mcap), "timeout"

# ── Scan (Phase A + B) ───────────────────────────────────────────────────
def scan_all():
    cur = int(rpc("eth_blockNumber", []), 16)
    fb_a = cur - BLOCKS_WIN
    print(f"[1] cur block: {cur:,}  29d window: {fb_a:,} → {cur:,}")

    # Phase A: PURCHASE 29d → D buys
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
                if not p or p["actor"] != D_WALLET or p["qi"] <= 0: continue
                d_buys.append(p)
            done += 1
            if done % 20 == 0:
                print(f"  {done}/{len(chunks)}  scanned={total_scanned:,}  D_buys={len(d_buys):,}  ({time.time()-t0:.0f}s)", flush=True)
    print(f"  done. D real buys={len(d_buys):,}  err={err1}  ({time.time()-t0:.0f}s)")

    # Phase B: per-buy hold-window scan (merged)
    print(f"[3] per-buy hold-window scan (WIN_HOLD={WIN_HOLD})…")
    t1 = time.time()
    intervals = sorted([(b["blk"], b["blk"]+WIN_HOLD) for b in d_buys])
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
    print(f"  {len(d_buys)} buys → {len(merged)} windows → {len(chunks_b)} chunks")

    target_tokens = {b["token"] for b in d_buys}
    all_events = defaultdict(list)
    d_sells_by_tok = defaultdict(list)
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
                top0 = lg["topics"][0].lower()
                is_buy = (top0 == TOPIC_BUY)
                p = parse_swap(lg, is_buy)
                if not p or p["token"] not in target_tokens: continue
                all_events[p["token"]].append(p)
                n_kept += 1
                if p["actor"] == D_WALLET and not is_buy:
                    d_sells_by_tok[p["token"]].append(p["blk"])
            done += 1
            if done % 20 == 0:
                print(f"  {done}/{len(chunks_b)}  scanned={n_scan:,}  kept={n_kept:,}  ({time.time()-t1:.0f}s)", flush=True)
    print(f"  done. kept={n_kept:,}  err={err2}  ({time.time()-t1:.0f}s)")

    return d_buys, dict(all_events), dict(d_sells_by_tok), cur, fb_a

# ── Simulate for one delay ───────────────────────────────────────────────
def sim_one_delay(d_buys, all_events, d_sells_by_tok, delay):
    trades = []
    skip_low = 0; skip_no_post = 0
    for b in d_buys:
        tok = b["token"]; bb = b["blk"]
        evs = sorted(all_events.get(tok, []), key=lambda x: (x["blk"], x["logix"]))
        is_bnb = detect_is_bnb(evs if evs else [b])
        entry_ev = None; entry_mcap = 0.0; post = []
        for ev in evs:
            if ev["blk"] < bb + delay: continue
            if ev["blk"] - bb > WIN_HOLD: break
            m = mcap_usd(ev["qi"], ev["to"], is_bnb)
            if entry_ev is None:
                if m >= MIN_ENTRY_MCAP_USD:
                    entry_ev = ev; entry_mcap = m
                else:
                    break   # first qualifying-block event below $2k → skip
            else:
                post.append(ev)
        if entry_ev is None:
            if not any(ev["blk"] >= bb + delay for ev in evs):
                skip_no_post += 1
            else:
                skip_low += 1
            continue
        pnl_a, reason_a = sim_mirror_d_sell(post, d_sells_by_tok.get(tok, []),
                                            entry_ev["blk"], entry_mcap, is_bnb)
        pnl_b, reason_b = sim_adaptive_trail(post, entry_mcap, is_bnb)
        trades.append({
            "token": tok, "d_buy_block": bb, "entry_block": entry_ev["blk"],
            "entry_mcap": round(entry_mcap, 2),
            "pnl_mirror": round(pnl_a, 4), "reason_mirror": reason_a,
            "pnl_adaptive": round(pnl_b, 4), "reason_adaptive": reason_b,
        })
    return trades, skip_low, skip_no_post

# ── Main ─────────────────────────────────────────────────────────────────
def main():
    # Phase A + B with pickle cache
    if CACHE_PKL.exists():
        print(f"[0] cache found at {CACHE_PKL} — loading instead of re-scanning")
        with open(CACHE_PKL, "rb") as f:
            d_buys, all_events, d_sells_by_tok, cur, fb_a = pickle.load(f)
        print(f"  loaded {len(d_buys)} D buys, {sum(len(v) for v in all_events.values())} events")
    else:
        d_buys, all_events, d_sells_by_tok, cur, fb_a = scan_all()
        with open(CACHE_PKL, "wb") as f:
            pickle.dump((d_buys, all_events, d_sells_by_tok, cur, fb_a), f)
        print(f"  cached -> {CACHE_PKL}")

    # Phase C: simulate each delay
    print(f"\n[4] simulating entry delays {DELAYS}…")
    results = {}
    for d in DELAYS:
        trades, skip_low, skip_no_post = sim_one_delay(d_buys, all_events, d_sells_by_tok, d)
        n = len(trades)
        if n == 0:
            results[d] = None; continue
        tot_m = sum(t["pnl_mirror"]   for t in trades)
        tot_a = sum(t["pnl_adaptive"] for t in trades)
        win_m = sum(1 for t in trades if t["pnl_mirror"]   > 0) / n * 100
        win_a = sum(1 for t in trades if t["pnl_adaptive"] > 0) / n * 100
        results[d] = {
            "n": n, "skip_low": skip_low, "skip_no_post": skip_no_post,
            "tot_m": tot_m, "tot_a": tot_a,
            "avg_m": tot_m/n, "avg_a": tot_a/n,
            "win_m": win_m, "win_a": win_a,
            "trades": trades,
        }

    # Phase D: print + CSV + MD
    span_days = round(BLOCKS_WIN / BLOCKS_DAY, 1)
    print(f"\n=== ENTRY DELAY SWEEP (29d window, 0.03 BNB sizing) ===")
    print(f"\n{'delay':>6} {'n':>5} {'skip_low':>9} {'skip_nopost':>12}  | {'mirror $/tr':>12} {'mirror win%':>12} {'mirror $/day':>13} | {'adapt $/tr':>11} {'adapt win%':>11} {'adapt $/day':>12}")
    print("-" * 130)
    for d in DELAYS:
        r = results[d]
        if r is None:
            print(f"{d:>6} (no trades)"); continue
        print(f"+{d:<5} {r['n']:>5} {r['skip_low']:>9} {r['skip_no_post']:>12}  | ${r['avg_m']:>10,.2f} {r['win_m']:>10.1f}% ${r['tot_m']/span_days:>11,.2f} | ${r['avg_a']:>9,.2f} {r['win_a']:>9.1f}% ${r['tot_a']/span_days:>10,.2f}")

    # CSV: per-trade per-delay PnL
    # Schema: delay,token,d_buy_block,entry_block,entry_mcap,pnl_mirror,pnl_adaptive
    with open(OUT_CSV, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["delay","token","d_buy_block","entry_block","entry_mcap",
                    "pnl_mirror_usd","reason_mirror","pnl_adaptive_usd","reason_adaptive"])
        for d in DELAYS:
            r = results[d]
            if r is None: continue
            for t in r["trades"]:
                w.writerow([d, t["token"], t["d_buy_block"], t["entry_block"],
                            t["entry_mcap"], t["pnl_mirror"], t["reason_mirror"],
                            t["pnl_adaptive"], t["reason_adaptive"]])

    # MD summary
    md = [f"# D-copy entry-delay sweep (2026-05-31)\n",
          f"Window: last {span_days} days. {len(d_buys)} D buys this month.",
          f"Per-delay: enter at first event with `blk ≥ D_buy + delay` AND `mcap ≥ \\$2k`.",
          f"Sizing: 0.03 BNB. Costs: {int(FEE_PER_SIDE*100)}% fee/side + slip + gas.\n",
          "## Results grid\n",
          "| Entry delay | trades | skip_low | mirror $/tr | mirror win% | mirror $/day | **adaptive $/tr** | **adaptive win%** | **adaptive $/day** |",
          "|---|---|---|---|---|---|---|---|---|"]
    for d in DELAYS:
        r = results[d]
        if r is None: md.append(f"| +{d} | (no trades) |"); continue
        md.append(f"| **+{d}** | {r['n']} | {r['skip_low']} | ${r['avg_m']:+,.2f} | {r['win_m']:.1f}% | ${r['tot_m']/span_days:+,.2f} | **${r['avg_a']:+,.2f}** | **{r['win_a']:.1f}%** | **${r['tot_a']/span_days:+,.2f}** |")
    md.append("")
    md.append("## How latency hurts")
    if results.get(1) and results.get(3):
        r1, r3 = results[1], results[3]
        delta_pct_a = (r3["tot_a"] - r1["tot_a"]) / max(1e-6, abs(r1["tot_a"])) * 100
        md.append(f"- Adaptive: +1blk → ${r1['tot_a']/span_days:+,.2f}/day,  +3blk → ${r3['tot_a']/span_days:+,.2f}/day  ({delta_pct_a:+.1f}% delta)")
        delta_pct_m = (r3["tot_m"] - r1["tot_m"]) / max(1e-6, abs(r1["tot_m"])) * 100
        md.append(f"- Mirror:   +1blk → ${r1['tot_m']/span_days:+,.2f}/day,  +3blk → ${r3['tot_m']/span_days:+,.2f}/day  ({delta_pct_m:+.1f}% delta)")
    OUT_MD.write_text("\n".join(md))
    print(f"\nCSV: {OUT_CSV}\nMD : {OUT_MD}")


if __name__ == "__main__":
    main()
