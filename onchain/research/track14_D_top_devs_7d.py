#!/usr/bin/env python3
"""
track14_D_top_devs_7d.py — find top devs that KOL D actually bought from
over the last 7 days, using on-chain PROXY_MANAGER PURCHASE events.

D = 0x2ce9d43d1cba6ae31d7f07bfe0098dfa2d833373

Why on-chain (not Dune): Dune is unavailable for this query path.
Why "really bought": we scan PROXY_MANAGER PURCHASE events with account==D.
   Scammers can spam D with Transfer events but cannot forge a PURCHASE event
   (only D's private key signs a buy tx). Additional filter: quote_in > 0
   (D paid some BNB/USD1).

Pipeline:
  1. scan PURCHASE events (PROXY_MANAGER, topic0=TOPIC_BUY) for last 7d.
     Filter rows where data word 1 (actor) == D and quote_in > 0.
     Extract token addresses + amounts.
  2. scan TokenCreate events on PROXY_MANAGER for last 14d (=cover older
     tokens that D recently bought) → map token → dev.
  3. count tokens per dev → top 10.

Output:
  research/2026-05-28_D_top_devs_7d.csv
  console: ranked list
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
TOPIC_CREATE = "0x396d5e902b675b032348d3d2e9517ee8f0c4a926603fbc075d3d282ff00cad20"

BLOCKS_7D    = 1_344_000      # ~7 days at 0.45s/block
BLOCKS_14D   = 2_688_000      # ~14 days lookback for token creator mapping
CHUNK        = 10_000
WORKERS      = 6
MIN_PER_ENDPOINT_INTERVAL = 0.5

BNB_USD      = 640.0
# any single event with quote_in/1e18 <= this strongly implies BNB quote
BNB_MAX_REASONABLE = 0.05
USD1_MIN_REASONABLE = 100.0

OUT_CSV = Path("/home/kyi/LuminaV2/onchain/research/2026-05-28_D_top_devs_7d.csv")

RPC_URLS_PRIMARY = [
    "https://nodes.mewapi.io/rpc/bsc",
    "https://bsc.lava.build",
]
RPC_URLS_FALLBACK = [
    "https://bsc.drpc.org",
    "https://bnb.api.onfinality.io/public",
]
ALL_RPCS = RPC_URLS_PRIMARY + RPC_URLS_FALLBACK

# ── RPC helpers (same pattern as track13_v5) ─────────────────────────────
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

def parse_purchase(log):
    """four.meme PURCHASE: data words 0=token, 1=actor, 3=tokens_out, 4=quote_in."""
    d = log.get("data","").removeprefix("0x")
    if len(d) < 8*64: return None
    token = "0x" + _w(d,0)[24:].lower()
    actor = "0x" + _w(d,1)[24:].lower()
    qi    = int(_w(d,4), 16)
    to_   = int(_w(d,3), 16)
    blk   = int(log["blockNumber"], 16)
    tx    = log.get("transactionHash", "")
    return token, actor, blk, qi, to_, tx

def parse_create(log):
    """TokenCreate: data word 0 = creator, word 1 = token."""
    d = log.get("data","").removeprefix("0x")
    if len(d) < 128: return None
    creator = "0x" + _w(d,0)[24:].lower()
    token   = "0x" + _w(d,1)[24:].lower()
    blk     = int(log["blockNumber"], 16)
    return token, creator, blk

# ── Main ─────────────────────────────────────────────────────────────────
def main():
    cur = int(rpc("eth_blockNumber", []), 16)
    fb_7d  = cur - BLOCKS_7D
    fb_14d = cur - BLOCKS_14D
    print(f"[1] cur block: {cur:,}   7d window: {fb_7d:,} → {cur:,}")

    # PHASE 1: pull all PURCHASE events, filter to D's real buys (in-memory)
    print(f"[2] scanning PROXY_MANAGER PURCHASE (last 7d, chunk={CHUNK:,}, workers={WORKERS})…")
    t0 = time.time()
    chunks = list(chunked(fb_7d, cur, CHUNK))
    d_buys = []  # (token, blk, quote_in_raw, tokens_out_raw, tx)
    total_buys_scanned = 0
    err_chunks = 0
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futs = {pool.submit(get_logs, PROXY, [TOPIC_BUY], lo, hi): (lo,hi) for lo,hi in chunks}
        done = 0
        for fut in as_completed(futs):
            lo,hi = futs[fut]
            try: logs = fut.result()
            except Exception as e:
                print(f"  [ERR] {lo}-{hi}: {e}"); err_chunks += 1; continue
            total_buys_scanned += len(logs)
            for lg in logs:
                p = parse_purchase(lg)
                if not p: continue
                token, actor, blk, qi, to_, tx = p
                if actor != D_WALLET: continue
                if qi <= 0: continue   # D didn't actually pay → skip
                d_buys.append((token, blk, qi, to_, tx))
            done += 1
            if done % 10 == 0:
                print(f"  {done}/{len(chunks)}  buys_scanned={total_buys_scanned:,}  D's_real_buys={len(d_buys):,}  ({time.time()-t0:.0f}s)", flush=True)
    print(f"  done. total purchases={total_buys_scanned:,}  D's real buys={len(d_buys):,}  err_chunks={err_chunks}  ({time.time()-t0:.0f}s)")

    if not d_buys:
        print("No D buys in window. Exit."); return

    # Group D's buys by token
    by_token = defaultdict(list)  # token -> list of (blk, qi_raw, to_raw, tx)
    for tok, blk, qi, to_, tx in d_buys:
        by_token[tok].append((blk, qi, to_, tx))
    print(f"  unique tokens D bought from in 7d: {len(by_token):,}")

    # PHASE 2: TokenCreate scan (14d) → map token → creator
    print(f"[3] scanning TokenCreate (last 14d, chunk={CHUNK:,}, workers={WORKERS}) to find each token's dev…")
    t1 = time.time()
    chunks = list(chunked(fb_14d, cur, CHUNK))
    creator_map = {}  # token -> (creator, create_block)
    err_chunks2 = 0
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futs = {pool.submit(get_logs, PROXY, [TOPIC_CREATE], lo, hi): (lo,hi) for lo,hi in chunks}
        done = 0
        for fut in as_completed(futs):
            lo,hi = futs[fut]
            try: logs = fut.result()
            except Exception as e:
                print(f"  [ERR] {lo}-{hi}: {e}"); err_chunks2 += 1; continue
            for lg in logs:
                p = parse_create(lg)
                if not p: continue
                tok, creator, blk = p
                if tok in by_token:
                    creator_map[tok] = (creator, blk)
            done += 1
            if done % 20 == 0:
                print(f"  {done}/{len(chunks)}  mapped={len(creator_map):,}/{len(by_token):,}  ({time.time()-t1:.0f}s)", flush=True)
    print(f"  done. tokens mapped to creator: {len(creator_map):,}/{len(by_token):,}  err_chunks={err_chunks2}  ({time.time()-t1:.0f}s)")

    # PHASE 3: aggregate per dev
    def quote_kind(events):
        """BNB if any event quote/1e18 <= 0.05, USD1 if max >= 100, else BNB fallback."""
        vals = [qi/1e18 for blk,qi,to_,tx in events if qi>0]
        if not vals: return "BNB"
        if min(vals) <= BNB_MAX_REASONABLE: return "BNB"
        if max(vals) >= USD1_MIN_REASONABLE: return "USD1"
        return "BNB"

    per_dev = defaultdict(lambda: {"n_tokens":0, "tokens":[], "total_usd":0.0,
                                    "first_blk":None, "last_blk":None})
    unmapped = []
    for tok, events in by_token.items():
        if tok not in creator_map:
            unmapped.append(tok); continue
        creator, _cb = creator_map[tok]
        s = per_dev[creator]
        s["n_tokens"] += 1
        s["tokens"].append(tok)
        qk = quote_kind(events)
        for blk, qi, to_, tx in events:
            raw = qi / 1e18
            usd = raw * BNB_USD if qk == "BNB" else raw
            s["total_usd"] += usd
            if s["first_blk"] is None or blk < s["first_blk"]: s["first_blk"] = blk
            if s["last_blk"]  is None or blk > s["last_blk"]:  s["last_blk"]  = blk

    print(f"  unique devs D bought from: {len(per_dev)}  (unmapped tokens: {len(unmapped)})")

    # Top 10
    ranked = sorted(per_dev.items(), key=lambda kv: (-kv[1]["n_tokens"], -kv[1]["total_usd"]))
    print(f"\n=== TOP {min(10,len(ranked))} DEVS D BOUGHT FROM (last 7d) ===")
    print(f"{'#':>3} {'dev':<44} {'n_toks':>7} {'total_usd':>11} {'first→last blk':<28}")
    for i,(dev,s) in enumerate(ranked[:10], 1):
        print(f"{i:>3} {dev:<44} {s['n_tokens']:>7} ${s['total_usd']:>10,.0f}  {s['first_blk']:>10,d} → {s['last_blk']:>10,d}")

    # Write CSV (top 50 for context)
    with open(OUT_CSV, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["rank","dev_wallet","n_tokens_bought_by_D","total_usd_spent_by_D",
                    "first_buy_block","last_buy_block","sample_tokens"])
        for i,(dev,s) in enumerate(ranked[:50], 1):
            sample = ",".join(s["tokens"][:5])
            w.writerow([i, dev, s["n_tokens"], f"{s['total_usd']:.0f}",
                        s["first_blk"], s["last_blk"], sample])
    print(f"\nCSV: {OUT_CSV}  (top 50 written, full set has {len(ranked)} devs)")


if __name__ == "__main__":
    main()
