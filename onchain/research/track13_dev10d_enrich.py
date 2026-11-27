#!/usr/bin/env python3
"""
track13_dev10d_enrich.py — enrich dune_magnet_dev.csv with last-10d per-dev
launch + peak-mcap distribution + migration metrics, sniper-relevant.

Pipeline (using publicnode BSC RPC, no local CH dependency):
  1. eth_blockNumber  ->  current. from_block = current - 1,920,000  (~10d)
  2. eth_getLogs PROXY_MANAGER TOPIC_CREATED      -> all token creates in 10d
       filter creator IN {251 devs in dune_magnet_dev.csv}
       -> qualifying tokens
  3. eth_getLogs PROXY_MANAGER TOPIC_PURCHASE|SALE -> all swap events in 10d
       stream-filter to qualifying tokens
       per token: gather (block, quote_in_raw, tokens_out_raw, is_buy)
  4. eth_getLogs PCS_V2_FACTORY TOPIC_PAIR_CREATED -> migrated tokens set
  5. per token compute:
       - quote (BNB vs USD1) via min/max heuristic on its events
       - entry_mcap  = first swap mcap
       - peak_mcap   = max over all swaps
       - migrated    = token addr in PCS pair set
  6. per dev aggregate:
       n_launches_10d, migrated_10d, migration_rate_pct,
       rate_mcap_gt_10k/20k/30k, median_peak_mcap, median_entry_mcap,
       median_secs_to_peak (blocks * 0.45), n_swaps_avg, n_buyers_avg
  7. merge with original CSV; sort by rate_mcap_gt_10k DESC
  8. write enriched CSV + brief MD summary.
"""
import csv, json, os, sys, time, urllib.request, threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from itertools import count
from pathlib import Path

# ── Config ───────────────────────────────────────────────────────────────
# Reliable archive RPCs at ~2 rps each, 10k blk getLogs range.
# Round-robin: each call goes to a different endpoint to spread load.
# Fallbacks: drpc + onfinality (heavily rate-limited, used only on retry).
RPC_URLS_PRIMARY = [
    "https://nodes.mewapi.io/rpc/bsc",
    "https://bsc.lava.build",
]
RPC_URLS_FALLBACK = [
    "https://bsc.drpc.org",
    "https://bnb.api.onfinality.io/public",
]
PROXY        = "0x5c952063c7fc8610ffdb798152d69f0b9550762b"
PCS_FACTORY  = "0xca143ce32fe78f1f7019d7d551a6402fc5350c73"
TOPIC_CREATE = "0x396d5e902b675b032348d3d2e9517ee8f0c4a926603fbc075d3d282ff00cad20"
TOPIC_BUY    = "0x7db52723a3b2cdd6164364b3b766e65e540d7be48ffa89582956d8eaebe62942"
TOPIC_SALE   = "0x0a5575b3648bae2210cee56bf33254cc1ddfbc7bf637c0af2ac18b14fb1bae19"
TOPIC_PAIR   = "0x0d3648bd0f6ba80134a33ba9275ac585d9d315f0ad8355cddefde31afa28d0e9"

BLOCKS_10D   = 1_920_000       # ~10 days at 0.45s/block
CHUNK_CREATE = 10_000          # 10k range
CHUNK_SWAP   = 10_000
CHUNK_PAIR   = 10_000
WORKERS      = 6               # parallel scan; per-endpoint pacing limits actual rps
MIN_PER_ENDPOINT_INTERVAL = 0.5  # 2 rps per endpoint × 2 primary = 4 rps aggregate
BNB_USD      = 640.0
TOTAL_SUPPLY = 1_000_000_000

CSV_IN       = "/home/kyi/LuminaV2/onchain/dune_magnet_dev.csv"
CSV_OUT      = "/home/kyi/LuminaV2/onchain/research/2026-05-27_dev_10d_enrich.csv"
MD_OUT       = "/home/kyi/LuminaV2/onchain/research/2026-05-27_dev_10d_enrich.md"

# ── RPC helpers ──────────────────────────────────────────────────────────
_id = count(1)
ALL_RPCS = RPC_URLS_PRIMARY + RPC_URLS_FALLBACK
_ep_locks = {u: threading.Lock() for u in ALL_RPCS}
_ep_next  = {u: 0.0 for u in ALL_RPCS}     # next allowed wall-clock send time per endpoint
_rr_lock  = threading.Lock()
_rr_idx   = [0]   # round-robin index across primary endpoints

def _next_endpoint():
    """Round-robin selection across primary endpoints."""
    with _rr_lock:
        u = RPC_URLS_PRIMARY[_rr_idx[0] % len(RPC_URLS_PRIMARY)]
        _rr_idx[0] += 1
        return u

def _pace_endpoint(url):
    """Enforce ≥ MIN_PER_ENDPOINT_INTERVAL between successive sends for THIS endpoint."""
    with _ep_locks[url]:
        now = time.time()
        wait = _ep_next[url] - now
        if wait > 0: time.sleep(wait)
        _ep_next[url] = max(now, _ep_next[url]) + MIN_PER_ENDPOINT_INTERVAL

def rpc(method, params, timeout=90):
    body = json.dumps({"jsonrpc":"2.0","id":next(_id),"method":method,"params":params}).encode()
    last = None
    # Build attempt sequence: 12 attempts cycling primaries first, then fallbacks
    attempt_urls = (RPC_URLS_PRIMARY * 6 + RPC_URLS_FALLBACK * 3)[:20]
    for attempt, url in enumerate(attempt_urls):
        # First attempt should round-robin to balance load
        if attempt == 0: url = _next_endpoint()
        _pace_endpoint(url)
        req = urllib.request.Request(url, data=body, headers={
            "Content-Type":"application/json",
            "User-Agent":"Mozilla/5.0",
        })
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                d = json.loads(r.read())
                if "error" in d:
                    msg = str(d["error"]).lower()
                    if "too many" in msg or "rate" in msg or "limit" in msg or "pruned" in msg:
                        # Push this endpoint's next-OK further out, try a different one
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

def get_logs(address, topics, fb, tb):
    return rpc("eth_getLogs", [{
        "address": address, "topics": topics,
        "fromBlock": hex(fb), "toBlock": hex(tb),
    }])

def chunked(fb, tb, sz):
    while fb <= tb:
        nxt = min(fb + sz - 1, tb); yield (fb, nxt); fb = nxt + 1

# ── Parsing ──────────────────────────────────────────────────────────────
def _w(data, i): return data[i*64:(i+1)*64]

def parse_create(log):
    """data: word0=creator, word1=token (per scan_token_created.py)"""
    d = log.get("data","").removeprefix("0x")
    if len(d) < 128: return None
    creator = "0x" + _w(d,0)[24:].lower()
    token   = "0x" + _w(d,1)[24:].lower()
    return (token, creator, int(log["blockNumber"], 16))

def parse_swap(log):
    """data: word0=token, word3=tokens_out, word4=quote_in (per scan_launchpad_buyers.py)"""
    d = log.get("data","").removeprefix("0x")
    if len(d) < 8*64: return None
    token   = "0x" + _w(d,0)[24:].lower()
    blk     = int(log["blockNumber"], 16)
    is_buy  = log["topics"][0].lower() == TOPIC_BUY
    quote_in    = int(_w(d,4), 16)
    tokens_out  = int(_w(d,3), 16)
    return (token, blk, 1 if is_buy else 0, quote_in, tokens_out)

def parse_pair(log):
    """PairCreated topics: [sig, token0, token1]. Returns set of both tokens."""
    t = log.get("topics", [])
    if len(t) < 3: return ()
    a = "0x" + t[1][26:].lower()
    b = "0x" + t[2][26:].lower()
    return (a, b)

# ── Main ─────────────────────────────────────────────────────────────────
def main():
    # Load 251 devs from CSV
    devs = []
    with open(CSV_IN) as f:
        r = csv.DictReader(f)
        for row in r:
            devs.append(row)
    dev_set = {d["deployer_wallet"].lower() for d in devs}
    print(f"[0] loaded {len(devs)} devs from {CSV_IN}")

    # Current block + 10d window
    cur = int(rpc("eth_blockNumber", []), 16)
    from_b = cur - BLOCKS_10D
    to_b   = cur
    print(f"[1] block window: {from_b:,} → {to_b:,}  ({BLOCKS_10D:,} blocks ≈ 10d)")

    # ── Phase 2: TokenCreate scan ──
    print(f"[2] scanning TokenCreate (chunk={CHUNK_CREATE:,}, workers={WORKERS})…")
    t0 = time.time()
    chunks = list(chunked(from_b, to_b, CHUNK_CREATE))
    creates = []  # (token, creator, block)
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futs = {pool.submit(get_logs, PROXY, [TOPIC_CREATE], lo, hi): (lo,hi) for lo,hi in chunks}
        done = 0
        for fut in as_completed(futs):
            lo,hi = futs[fut]
            try: logs = fut.result()
            except Exception as e:
                print(f"  [ERR] {lo}-{hi}: {e}"); continue
            for lg in logs:
                p = parse_create(lg)
                if p: creates.append(p)
            done += 1
            if done % 5 == 0:
                print(f"  {done}/{len(chunks)} chunks  creates={len(creates):,}  ({time.time()-t0:.0f}s)", flush=True)
    print(f"  done. total creates={len(creates):,} ({time.time()-t0:.0f}s)")

    # Filter to our devs
    qual = {tok: (creator, blk) for tok, creator, blk in creates if creator in dev_set}
    print(f"  qualifying tokens (launched by our 251 devs): {len(qual):,}")

    # Initialize per-token storage for events
    tok_events = defaultdict(list)  # token -> list of (block, is_buy, quote_in_raw, tokens_out_raw)

    # ── Phase 3: PURCHASE + SALE scan (BIG) ──
    print(f"[3] scanning PURCHASE+SALE (chunk={CHUNK_SWAP:,}, workers={WORKERS})…")
    t0 = time.time()
    chunks = list(chunked(from_b, to_b, CHUNK_SWAP))
    total_swaps = 0
    kept_swaps = 0
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futs = {pool.submit(get_logs, PROXY, [[TOPIC_BUY, TOPIC_SALE]], lo, hi): (lo,hi) for lo,hi in chunks}
        done = 0
        for fut in as_completed(futs):
            lo,hi = futs[fut]
            try: logs = fut.result()
            except Exception as e:
                print(f"  [ERR] {lo}-{hi}: {e}"); continue
            total_swaps += len(logs)
            for lg in logs:
                p = parse_swap(lg)
                if not p: continue
                tok, blk, is_buy, qi, to_ = p
                if tok in qual:
                    tok_events[tok].append((blk, is_buy, qi, to_))
                    kept_swaps += 1
            done += 1
            if done % 10 == 0:
                print(f"  {done}/{len(chunks)}  total_swaps={total_swaps:,}  kept={kept_swaps:,}  ({time.time()-t0:.0f}s)", flush=True)
    print(f"  done. total swaps scanned={total_swaps:,}  kept={kept_swaps:,} ({time.time()-t0:.0f}s)")

    # ── Phase 4: PCS V2 PairCreated scan ──
    print(f"[4] scanning PCS V2 PairCreated (chunk={CHUNK_PAIR:,}, workers={WORKERS})…")
    t0 = time.time()
    chunks = list(chunked(from_b, to_b, CHUNK_PAIR))
    migrated = set()
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futs = {pool.submit(get_logs, PCS_FACTORY, [TOPIC_PAIR], lo, hi): (lo,hi) for lo,hi in chunks}
        done = 0
        for fut in as_completed(futs):
            lo,hi = futs[fut]
            try: logs = fut.result()
            except Exception as e:
                print(f"  [ERR] {lo}-{hi}: {e}"); continue
            for lg in logs:
                ab = parse_pair(lg)
                if not ab: continue
                a,b = ab
                if a in qual: migrated.add(a)
                if b in qual: migrated.add(b)
            done += 1
            if done % 5 == 0:
                print(f"  {done}/{len(chunks)}  migrated={len(migrated):,}  ({time.time()-t0:.0f}s)", flush=True)
    print(f"  done. migrated tokens from our devs: {len(migrated):,} ({time.time()-t0:.0f}s)")

    # ── Phase 5: Per-token quote-aware mcap ──
    print(f"[5] computing per-token mcap (quote-aware)…")
    BNB_MAX_REASONABLE = 0.05    # raw/1e18: any single event ≤ this strongly implies BNB
    USD1_MIN_REASONABLE = 100.0  # raw/1e18: any single event ≥ this strongly implies USD1

    def detect_quote(evs):
        """Return True if BNB-quoted, False if USD1-quoted."""
        if not evs: return True
        vals = [ev[2]/1e18 for ev in evs if ev[2] > 0]
        if not vals: return True
        if min(vals) <= BNB_MAX_REASONABLE: return True
        if max(vals) >= USD1_MIN_REASONABLE: return False
        # fallback: BNB-mcap of peak event > $500k -> USD1
        # try BNB first; if peak > $500k recompute with USD1
        peak_bnb_mcap_usd = 0.0
        for blk, _, qi, to_ in evs:
            if to_ <= 0: continue
            m = (qi/to_) * TOTAL_SUPPLY
            usd = m * BNB_USD
            if usd > peak_bnb_mcap_usd: peak_bnb_mcap_usd = usd
        return peak_bnb_mcap_usd < 500_000

    tok_info = {}
    for tok, evs in tok_events.items():
        evs.sort(key=lambda x: x[0])
        is_bnb = detect_quote(evs)
        first = next((ev for ev in evs if ev[3] > 0), None)
        entry_mcap = 0.0
        peak_mcap  = 0.0
        peak_blk   = None
        for blk, _, qi, to_ in evs:
            if to_ <= 0: continue
            m = (qi/to_) * TOTAL_SUPPLY
            usd = m * BNB_USD if is_bnb else m
            if peak_mcap < usd: peak_mcap = usd; peak_blk = blk
        if first:
            blk, _, qi, to_ = first
            m = (qi/to_) * TOTAL_SUPPLY
            entry_mcap = m * BNB_USD if is_bnb else m
        creator, create_blk = qual[tok]
        secs_to_peak = ((peak_blk - create_blk) * 0.45) if peak_blk else None
        tok_info[tok] = {
            "creator": creator, "create_block": create_blk,
            "is_bnb": is_bnb, "n_events": len(evs),
            "entry_mcap": entry_mcap, "peak_mcap": peak_mcap,
            "secs_to_peak": secs_to_peak,
            "n_unique_buyers": None,  # filled below if needed
            "migrated": tok in migrated,
        }
    # tokens with 0 events still count as launches (just 0 mcap)
    for tok, (creator, blk) in qual.items():
        if tok not in tok_info:
            tok_info[tok] = {
                "creator": creator, "create_block": blk,
                "is_bnb": True, "n_events": 0,
                "entry_mcap": 0.0, "peak_mcap": 0.0,
                "secs_to_peak": None, "n_unique_buyers": None,
                "migrated": tok in migrated,
            }
    print(f"  computed mcap for {len(tok_info):,} tokens")

    # ── Phase 6: Per-dev aggregation ──
    print(f"[6] aggregating per dev…")
    def median(xs):
        xs = sorted(xs);  n = len(xs)
        return 0.0 if n == 0 else (xs[n//2] if n%2 else (xs[n//2-1]+xs[n//2])/2)

    per_dev = defaultdict(list)
    for tok, info in tok_info.items():
        per_dev[info["creator"]].append((tok, info))

    dev_stats = {}
    for dev, toks in per_dev.items():
        n = len(toks)
        n_mig = sum(1 for _,i in toks if i["migrated"])
        peaks = [i["peak_mcap"] for _,i in toks]
        entries = [i["entry_mcap"] for _,i in toks]
        gt10 = sum(1 for p in peaks if p >= 10_000)
        gt20 = sum(1 for p in peaks if p >= 20_000)
        gt30 = sum(1 for p in peaks if p >= 30_000)
        gt50 = sum(1 for p in peaks if p >= 50_000)
        gt100= sum(1 for p in peaks if p >= 100_000)
        nev_list = [i["n_events"] for _,i in toks]
        sp_list  = [i["secs_to_peak"] for _,i in toks if i["secs_to_peak"] is not None and i["peak_mcap"]>=10_000]
        dev_stats[dev] = {
            "n_launches_10d":       n,
            "n_migrated_10d":       n_mig,
            "migration_rate_10d_pct": round(100.0*n_mig/n, 2) if n else 0.0,
            "rate_mcap_gt_10k_pct": round(100.0*gt10/n, 2) if n else 0.0,
            "rate_mcap_gt_20k_pct":round(100.0*gt20/n, 2) if n else 0.0,
            "rate_mcap_gt_30k_pct":round(100.0*gt30/n, 2) if n else 0.0,
            "rate_mcap_gt_50k_pct":round(100.0*gt50/n, 2) if n else 0.0,
            "rate_mcap_gt_100k_pct":round(100.0*gt100/n, 2) if n else 0.0,
            "median_peak_mcap":    round(median(peaks), 0),
            "max_peak_mcap":       round(max(peaks) if peaks else 0, 0),
            "median_entry_mcap":   round(median(entries), 0),
            "avg_swaps_per_token": round(sum(nev_list)/max(1,n), 1),
            "median_secs_to_peak_gt10k": round(median(sp_list), 1) if sp_list else None,
        }

    # ── Phase 7: merge with original CSV + sort + write ──
    print(f"[7] writing enriched CSV…")
    extra_cols = [
        "n_launches_10d","n_migrated_10d","migration_rate_10d_pct",
        "rate_mcap_gt_10k_pct","rate_mcap_gt_20k_pct","rate_mcap_gt_30k_pct",
        "rate_mcap_gt_50k_pct","rate_mcap_gt_100k_pct",
        "median_peak_mcap","max_peak_mcap","median_entry_mcap",
        "avg_swaps_per_token","median_secs_to_peak_gt10k",
    ]
    out_rows = []
    for d in devs:
        w = d["deployer_wallet"].lower()
        s = dev_stats.get(w)
        row = dict(d)
        for c in extra_cols:
            row[c] = s[c] if s else (0 if c.startswith(("n_","avg_","median_peak","max_peak","median_entry","migration_rate"))
                                       or c.startswith("rate_") else None)
        out_rows.append(row)
    # sort by rate_mcap_gt_10k_pct desc, tiebreak n_launches_10d desc
    out_rows.sort(key=lambda r: (-(r["rate_mcap_gt_10k_pct"] or 0), -(r["n_launches_10d"] or 0)))
    fieldnames = list(devs[0].keys()) + extra_cols
    with open(CSV_OUT, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        for r in out_rows: w.writerow(r)
    print(f"  CSV: {CSV_OUT}")

    # ── Phase 8: brief MD summary (top 30 by rate_mcap_gt_10k_pct) ──
    md = [
        f"# Dev 10d enrich (2026-05-27)  — last 10d from block {from_b:,} → {to_b:,}\n",
        f"Universe: 251 devs from `dune_magnet_dev.csv` (filter total_launches > 10).",
        f"Source: publicnode BSC eth_getLogs.  Migration = PCS V2 PairCreated containing token.",
        f"Quote auto-detect: min-event <0.05 raw → BNB, max-event >100 raw → USD1, else BNB-formula >$500k → USD1.",
        f"",
        f"## Top 30 devs by `rate_mcap_gt_10k_pct` (min 3 launches in 10d)\n",
        "| Rank | Dev | n_10d | mig% | ≥10k% | ≥20k% | ≥30k% | ≥50k% | ≥100k% | med peak | max peak |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    rk = 0
    for r in out_rows:
        if (r["n_launches_10d"] or 0) < 3: continue
        rk += 1
        if rk > 30: break
        md.append(
            f"| {rk} | `{r['deployer_wallet']}` | {r['n_launches_10d']} | "
            f"{r['migration_rate_pct']}% | **{r['rate_mcap_gt_10k_pct']}%** | "
            f"{r['rate_mcap_gt_20k_pct']}% | {r['rate_mcap_gt_30k_pct']}% | "
            f"{r['rate_mcap_gt_50k_pct']}% | {r['rate_mcap_gt_100k_pct']}% | "
            f"${int(r['median_peak_mcap']):,} | ${int(r['max_peak_mcap']):,} |"
        )
    n_active = sum(1 for r in out_rows if (r["n_launches_10d"] or 0) >= 3)
    md.append("")
    md.append(f"## Activity summary")
    md.append(f"- Devs with ≥1 launch in 10d: **{sum(1 for r in out_rows if (r['n_launches_10d'] or 0)>=1)}** / {len(out_rows)}")
    md.append(f"- Devs with ≥3 launches in 10d: **{n_active}** / {len(out_rows)}")
    md.append(f"- Tokens scanned (10d, from our devs): **{len(qual):,}**")
    md.append(f"- Tokens migrated: **{len(migrated):,}**  ({100.0*len(migrated)/max(1,len(qual)):.1f}%)")
    Path(MD_OUT).write_text("\n".join(md))
    print(f"  MD : {MD_OUT}")
    print(f"\nDONE.")


if __name__ == "__main__":
    main()
