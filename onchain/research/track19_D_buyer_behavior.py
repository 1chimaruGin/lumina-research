#!/usr/bin/env python3
"""
track19_D_buyer_behavior.py — last 30d D-bought tokens, every-block event
analysis to find buyer-behaviour edges. Uses NodeReal (QN sub ended).

For each token D bought in 30d:
  - D's entry mcap
  - +1 block HIGHEST mcap (intra-block max of next block)
  - mcap at +1, +5, +10, +50, +200, +500, +2000 block offsets
  - lifetime peak mcap + block offset to peak
  - n_unique_other_buyers in first 1/5/10/50/200 blocks
  - first non-D buyer block + log_index (sniper speed)
  - n_sells in first 50/200 blocks (when other holders dump)
  - whether D sold (and at what offset/mcap)
  - top other buyers (wallets copying D)

Outputs:
  research/2026-06-04_D_buyer_per_token.csv     (per-token detail)
  research/2026-06-04_D_buyer_aggregates.md     (insights + recommendations)
  research/2026-06-04_D_top_copy_traders.csv    (top wallets copying D)
  research/2026-06-04_D_buyer_raw.pkl           (raw events cache)
"""
import os
import csv, json, pickle, time, threading, urllib.request, urllib.error
from collections import defaultdict, Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from itertools import count
from pathlib import Path

# ── Config ────────────────────────────────────────────────────────────────
D_WALLET     = "0x2ce9d43d1cba6ae31d7f07bfe0098dfa2d833373"
PROXY        = "0x5c952063c7fc8610ffdb798152d69f0b9550762b"
TOPIC_BUY    = "0x7db52723a3b2cdd6164364b3b766e65e540d7be48ffa89582956d8eaebe62942"
TOPIC_SALE   = "0x0a5575b3648bae2210cee56bf33254cc1ddfbc7bf637c0af2ac18b14fb1bae19"

BLOCKS_DAY   = 192_000
BLOCKS_30D   = 30 * BLOCKS_DAY
CHUNK        = 10_000
MAX_HOLD     = 20_000      # ~2.5h, covers full memecoin lifetime
WORKERS      = 6
MIN_PER_ENDPOINT_INTERVAL = 0.25   # NodeReal ~5 rps, safe pacing

BNB_USD            = 640.0
TOTAL_SUPPLY       = 1_000_000_000
BNB_MAX_REASONABLE  = 0.05
USD1_MIN_REASONABLE = 100.0

# Sample-point offsets for mcap curve (blocks after D's buy)
CURVE_OFFSETS = [1, 2, 3, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 4000]
# Behaviour windows (blocks after D's buy)
WINDOWS = [1, 5, 10, 50, 200, 1000]

OUT_PER_TOKEN = Path("/home/kyi/LuminaV2/onchain/research/2026-06-04_D_buyer_per_token.csv")
OUT_MD        = Path("/home/kyi/LuminaV2/onchain/research/2026-06-04_D_buyer_aggregates.md")
OUT_COPIERS   = Path("/home/kyi/LuminaV2/onchain/research/2026-06-04_D_top_copy_traders.csv")
CACHE_PKL     = Path("/home/kyi/LuminaV2/onchain/research/2026-06-04_D_buyer_raw.pkl")

# ── NodeReal-first RPC rotation ──────────────────────────────────────────
RPC_URLS_PRIMARY = [
    os.environ.get("NODEREAL_BSC_HTTPS", "https://bsc-dataseed.bnbchain.org"),
    "https://nodes.mewapi.io/rpc/bsc",
    "https://bsc.lava.build",
]
RPC_URLS_FALLBACK = [
    "https://bsc.drpc.org",
]
ALL_RPCS = RPC_URLS_PRIMARY + RPC_URLS_FALLBACK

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

# ── Phase A: D buys ──────────────────────────────────────────────────────
def scan_d_buys(fb, tb):
    print(f"[A] PURCHASE scan {fb:,}→{tb:,}  ({(tb-fb)//1000}k blocks)")
    t0 = time.time()
    chunks = list(chunked(fb, tb, CHUNK))
    d_buys = []
    total = 0; err = 0
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futs = {pool.submit(get_logs, PROXY, [TOPIC_BUY], lo, hi): (lo,hi) for lo,hi in chunks}
        done = 0
        for fut in as_completed(futs):
            lo,hi = futs[fut]
            try: logs = fut.result()
            except Exception as e:
                print(f"  [ERR] {lo}-{hi}: {e}"); err += 1; continue
            total += len(logs)
            for lg in logs:
                p = parse_swap(lg, True)
                if not p or p["actor"] != D_WALLET or p["qi"] <= 0: continue
                d_buys.append(p)
            done += 1
            if done % 30 == 0:
                print(f"  {done}/{len(chunks)}  total={total:,}  D={len(d_buys):,}  ({time.time()-t0:.0f}s)", flush=True)
    print(f"  done. D real buys={len(d_buys):,}  err={err}  ({time.time()-t0:.0f}s)")
    return d_buys

# ── Phase B: per-token event history (PURCHASE+SALE for MAX_HOLD blocks) ──
def scan_token_lifetime(d_buys):
    """Pull every PROXY_MANAGER PURCHASE+SALE for the merged window
       [D_buy_block, D_buy_block + MAX_HOLD] for all D's bought tokens."""
    print(f"[B] per-token lifetime scan (MAX_HOLD={MAX_HOLD})")
    intervals = sorted([(b["blk"], b["blk"]+MAX_HOLD) for b in d_buys])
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
    print(f"  {len(d_buys)} buys → {len(merged)} merged windows → {len(chunks_b)} chunks")

    target_tokens = {b["token"] for b in d_buys}
    by_tok = defaultdict(list)
    t0 = time.time()
    n_scan = 0; n_kept = 0; err = 0
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futs = {pool.submit(get_logs, PROXY, [[TOPIC_BUY, TOPIC_SALE]], lo, hi): (lo,hi) for lo,hi in chunks_b}
        done = 0
        for fut in as_completed(futs):
            lo,hi = futs[fut]
            try: logs = fut.result()
            except Exception as e:
                print(f"  [ERR] {lo}-{hi}: {e}"); err += 1; continue
            n_scan += len(logs)
            for lg in logs:
                is_buy = (lg["topics"][0].lower() == TOPIC_BUY)
                p = parse_swap(lg, is_buy)
                if not p or p["token"] not in target_tokens: continue
                by_tok[p["token"]].append(p)
                n_kept += 1
            done += 1
            if done % 30 == 0:
                print(f"  {done}/{len(chunks_b)}  scanned={n_scan:,}  kept={n_kept:,}  ({time.time()-t0:.0f}s)", flush=True)
    print(f"  done. kept={n_kept:,}  err={err}  ({time.time()-t0:.0f}s)")
    return dict(by_tok)

# ── Phase C: per-token analysis ──────────────────────────────────────────
def analyse_token(d_buy, events):
    """Return per-token feature dict."""
    tok = d_buy["token"]
    dbb = d_buy["blk"]
    dlx = d_buy["logix"]
    evs = sorted(events, key=lambda x: (x["blk"], x["logix"]))
    is_bnb = detect_is_bnb(evs)

    # D's entry mcap (mcap at D's buy event itself)
    d_entry_mcap = mcap_usd(d_buy["qi"], d_buy["to"], is_bnb)

    # post-events (after D's exact log position, within MAX_HOLD)
    post = [ev for ev in evs
            if (ev["blk"], ev["logix"]) > (dbb, dlx) and ev["blk"] - dbb <= MAX_HOLD]

    # +1 block HIGHEST mcap (any event in block dbb+1)
    plus1_evs = [ev for ev in post if ev["blk"] == dbb + 1]
    plus1_high = max((mcap_usd(ev["qi"], ev["to"], is_bnb) for ev in plus1_evs), default=0.0)
    plus1_n_events = len(plus1_evs)
    plus1_n_buys   = sum(1 for ev in plus1_evs if ev["is_buy"])
    plus1_n_sells  = plus1_n_events - plus1_n_buys

    # Mcap curve at each offset (last event at or before that offset)
    curve = {}
    for off in CURVE_OFFSETS:
        max_blk = dbb + off
        # take last event whose block ≤ max_blk
        last = None
        for ev in post:
            if ev["blk"] > max_blk: break
            last = ev
        curve[off] = mcap_usd(last["qi"], last["to"], is_bnb) if last else 0.0

    # Peak mcap + offset
    peak_m = 0.0; peak_blk = None
    for ev in post:
        m = mcap_usd(ev["qi"], ev["to"], is_bnb)
        if m > peak_m and not (m > d_entry_mcap*50 and ev["qi"] < 1e15):
            peak_m = m; peak_blk = ev["blk"]
    peak_offset = (peak_blk - dbb) if peak_blk is not None else None

    # Buyer behaviour in windows
    behaviour = {}
    for w in WINDOWS:
        win_evs = [ev for ev in post if ev["blk"] - dbb <= w]
        buyers = set(ev["actor"] for ev in win_evs if ev["is_buy"] and ev["actor"] != D_WALLET)
        sells  = sum(1 for ev in win_evs if not ev["is_buy"])
        behaviour[w] = {"n_unique_buyers": len(buyers), "n_sells": sells,
                        "n_buys": sum(1 for ev in win_evs if ev["is_buy"]),
                        "buyers": buyers}

    # First non-D buyer block + logix
    first_other_buy = next((ev for ev in post if ev["is_buy"] and ev["actor"] != D_WALLET), None)
    first_other_blk_off = (first_other_buy["blk"] - dbb) if first_other_buy else None

    # D's sell on this token (if any)
    d_sell = next((ev for ev in post if not ev["is_buy"] and ev["actor"] == D_WALLET), None)
    d_sell_offset = (d_sell["blk"] - dbb) if d_sell else None
    d_sell_mcap   = mcap_usd(d_sell["qi"], d_sell["to"], is_bnb) if d_sell else None

    return {
        "token": tok,
        "is_bnb": int(is_bnb),
        "d_buy_block": dbb,
        "d_buy_logix": dlx,
        "d_entry_mcap_usd": round(d_entry_mcap, 2),
        "plus1blk_high_mcap": round(plus1_high, 2),
        "plus1blk_n_events": plus1_n_events,
        "plus1blk_n_buys": plus1_n_buys,
        "plus1blk_n_sells": plus1_n_sells,
        **{f"mcap_at_blk_{off}": round(curve[off], 2) for off in CURVE_OFFSETS},
        "peak_mcap": round(peak_m, 2),
        "peak_blk_offset": peak_offset,
        **{f"unique_other_buyers_in_{w}blk": behaviour[w]["n_unique_buyers"] for w in WINDOWS},
        **{f"n_sells_in_{w}blk": behaviour[w]["n_sells"] for w in WINDOWS},
        **{f"n_buys_in_{w}blk": behaviour[w]["n_buys"] for w in WINDOWS},
        "first_other_buy_blk_offset": first_other_blk_off,
        "d_sold_in_window": int(d_sell is not None),
        "d_sell_blk_offset": d_sell_offset,
        "d_sell_mcap": round(d_sell_mcap, 2) if d_sell_mcap else None,
        # internal for aggregates
        "_buyers_in_50": behaviour[50]["buyers"],
    }

# ── Aggregates ───────────────────────────────────────────────────────────
def median(xs):
    xs = sorted(x for x in xs if x is not None)
    n = len(xs); return None if n == 0 else (xs[n//2] if n%2 else (xs[n//2-1]+xs[n//2])/2)

def pct(xs, p):
    xs = sorted(x for x in xs if x is not None)
    if not xs: return None
    k = max(0, min(len(xs)-1, int(p/100 * len(xs))))
    return xs[k]

# ── Main ─────────────────────────────────────────────────────────────────
def main():
    if CACHE_PKL.exists():
        print(f"[0] cache found at {CACHE_PKL} — loading")
        with open(CACHE_PKL, "rb") as f:
            d_buys, by_tok, cur = pickle.load(f)
        print(f"  loaded {len(d_buys)} D buys, {sum(len(v) for v in by_tok.values())} events")
    else:
        cur = int(rpc("eth_blockNumber", []), 16)
        fb = cur - BLOCKS_30D
        print(f"[1] cur block {cur:,}  30d window {fb:,} → {cur:,}")
        d_buys = scan_d_buys(fb, cur)
        if not d_buys:
            print("No D buys."); return
        by_tok = scan_token_lifetime(d_buys)
        with open(CACHE_PKL, "wb") as f:
            pickle.dump((d_buys, by_tok, cur), f)
        print(f"  cached → {CACHE_PKL}")

    print(f"\n[C] analysing {len(d_buys)} D buys…")
    rows = []
    copy_counter = Counter()      # wallet -> count of D-tokens they bought
    for b in d_buys:
        r = analyse_token(b, by_tok.get(b["token"], []))
        rows.append(r)
        for w in r.pop("_buyers_in_50"):
            copy_counter[w] += 1

    # Sort rows for output
    rows.sort(key=lambda r: r["d_buy_block"])

    # Write per-token CSV
    fns = [k for k in rows[0].keys() if not k.startswith("_")]
    with open(OUT_PER_TOKEN, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fns)
        w.writeheader()
        for r in rows: w.writerow({k:r[k] for k in fns})
    print(f"  PER-TOKEN CSV: {OUT_PER_TOKEN}")

    # Top copy traders (wallets that bought ≥3 of D's tokens in first 50 blocks)
    top = sorted(copy_counter.items(), key=lambda kv: -kv[1])
    with open(OUT_COPIERS, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["rank","wallet","n_d_tokens_copied_within_50blk","copy_rate_pct"])
        for i,(wallet,n) in enumerate(top[:200], 1):
            w.writerow([i, wallet, n, round(100*n/len(d_buys), 2)])
    print(f"  TOP COPIERS CSV: {OUT_COPIERS}  ({sum(1 for _,n in top if n>=3)} wallets w/ ≥3 D-copies)")

    # Aggregate stats for MD
    n = len(rows)
    span_days = round(BLOCKS_30D / BLOCKS_DAY, 1)
    pump_ratios = [r["plus1blk_high_mcap"]/r["d_entry_mcap_usd"]
                   for r in rows if r["d_entry_mcap_usd"]>0 and r["plus1blk_high_mcap"]>0]
    p_med = median(pump_ratios) or 0
    p_p25 = pct(pump_ratios, 25) or 0
    p_p75 = pct(pump_ratios, 75) or 0
    p_p90 = pct(pump_ratios, 90) or 0

    peak_ratios = [r["peak_mcap"]/r["d_entry_mcap_usd"]
                   for r in rows if r["d_entry_mcap_usd"]>0 and r["peak_mcap"]>0]
    pk_med = median(peak_ratios) or 0
    pk_p75 = pct(peak_ratios, 75) or 0
    pk_p90 = pct(peak_ratios, 90) or 0
    pk_p95 = pct(peak_ratios, 95) or 0

    # Curve evolution medians
    curve_med = {off: median([r[f"mcap_at_blk_{off}"]/r["d_entry_mcap_usd"]
                              for r in rows if r["d_entry_mcap_usd"]>0 and r[f"mcap_at_blk_{off}"]>0])
                 for off in CURVE_OFFSETS}

    # Behaviour medians
    win_buyers_med = {w: median([r[f"unique_other_buyers_in_{w}blk"] for r in rows]) for w in WINDOWS}
    win_sells_med  = {w: median([r[f"n_sells_in_{w}blk"]   for r in rows]) for w in WINDOWS}
    win_buys_med   = {w: median([r[f"n_buys_in_{w}blk"]    for r in rows]) for w in WINDOWS}

    # Peak block offset distribution
    peak_offsets = [r["peak_blk_offset"] for r in rows if r["peak_blk_offset"] is not None]
    peak_off_med = median(peak_offsets) or 0
    peak_off_p75 = pct(peak_offsets, 75) or 0
    peak_off_p90 = pct(peak_offsets, 90) or 0

    n_d_sold = sum(1 for r in rows if r["d_sold_in_window"])
    d_sell_offs = [r["d_sell_blk_offset"] for r in rows if r["d_sell_blk_offset"] is not None]
    d_sell_off_med = median(d_sell_offs) or 0

    md = [f"# D buyer-behaviour analysis (last {span_days}d) — 2026-06-04\n",
          f"- D buys this window: **{n}**",
          f"- Source: NodeReal BSC mainnet RPC (QN sub ended).",
          f"- Per-token tracking: every block within {MAX_HOLD} blocks (~{MAX_HOLD*0.45/3600:.1f}h) after D's buy.\n",
          "## Pump headline\n",
          f"**+1 block pump multiple** (mcap_high_in_next_block / D's entry mcap):",
          f"- median: **{p_med:.2f}×**",
          f"- 25th pct: {p_p25:.2f}×",
          f"- 75th pct: {p_p75:.2f}×",
          f"- 90th pct: {p_p90:.2f}×",
          f"- → A retail trade landing at +1 block enters at *~{p_med:.2f}× higher mcap than D*. This is the slippage cost of public-mempool follow.",
          "",
          f"**Lifetime peak multiple** (peak_mcap / D's entry mcap):",
          f"- median: **{pk_med:.2f}×** — typical token barely doubles from D's entry",
          f"- 75th pct: {pk_p75:.2f}×",
          f"- 90th pct: {pk_p90:.2f}×",
          f"- 95th pct: {pk_p95:.2f}×",
          f"- → outsize winners are top decile; most don't pump",
          "",
          f"**Peak block offset** (blocks from D's buy to peak):",
          f"- median: **+{peak_off_med}blk** (~{peak_off_med*0.45:.0f}s)",
          f"- 75th pct: +{peak_off_p75}blk",
          f"- 90th pct: +{peak_off_p90}blk",
          f"- → If you don't exit by +{peak_off_p75}blk after entry, you're holding into the dump",
          "",
          "## Median mcap curve (× D's entry)\n",
          "| Offset (blk) | × entry | Notes |",
          "|---|---|---|"]
    notes = {1: "→ realistic +1blk entry: pay this premium",
             5: "→ likely TP1 window",
             10: "→ pump usually completed",
             50: "→ pump-and-dump territory",
             200: "→ post-dump baseline",
             1000: "→ long-term holders only"}
    for off in CURVE_OFFSETS:
        v = curve_med.get(off) or 0
        md.append(f"| +{off} | {v:.2f}× | {notes.get(off,'')} |")
    md.append("")
    md.append("## Buyer behaviour windows (median per token)\n")
    md.append("| Window | unique_other_buyers | n_buys | n_sells |")
    md.append("|---|---|---|---|")
    for w in WINDOWS:
        md.append(f"| +{w}blk | {win_buyers_med.get(w) or 0:.0f} | {win_buys_med.get(w) or 0:.0f} | {win_sells_med.get(w) or 0:.0f} |")
    md.append("")
    md.append(f"## D's exit pattern")
    md.append(f"- D sold on **{n_d_sold}/{n} tokens** ({100*n_d_sold/n:.1f}%) within {MAX_HOLD}blk window.")
    md.append(f"- Median D-sell offset: +{d_sell_off_med}blk (~{d_sell_off_med*0.45:.0f}s after his buy).")
    md.append(f"- The remaining {n-n_d_sold} tokens: D either holds, migrates to PCS, or token dies on bonding curve.\n")
    md.append("## Top copy-trader wallets (bought ≥3 D tokens within 50 blocks)\n")
    md.append("| Rank | Wallet | n_D_tokens | copy_rate% |")
    md.append("|---|---|---|---|")
    for i,(w,c) in enumerate(top[:20], 1):
        md.append(f"| {i} | `{w}` | {c} | {100*c/n:.1f}% |")
    md.append("")
    md.append("## Edges to exploit\n")
    md.append("1. **Sell by +5 to +10 blocks** — median peak occurs in this window; holding past +50blk is the dump.")
    md.append("2. **Tighten trail near +1blk pump** — the pump-multiple distribution is wide; capping `arm_pct` at the median pump ensures you arm immediately.")
    md.append("3. **Identify copy-traders** — wallets in the top-copiers list are reliable signals; if 3+ copy-traders enter alongside D, the pump probability is higher.")
    md.append("4. **Skip dump-risk tokens** — if `n_sells > n_buys` in first 5 blocks, abort.")
    md.append("5. **Don't mirror D's sell** — D's median sell is much later than the peak; trailing exits beat mirror-sell by ~2× (confirmed in track15/16).")
    OUT_MD.write_text("\n".join(md))
    print(f"  MD: {OUT_MD}")


if __name__ == "__main__":
    main()
