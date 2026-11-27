#!/usr/bin/env python3
"""
daily_retrain.py — Multi-window dev/KOL/pair scoring via on-chain RPC scan.

Storage: ClickHouse (database `lumina`).
  Tokens, scan state, and the three score tables all live in CH.
  The legacy JSON cache is no longer read or written.
  A `watchlist_DAILY.json` snapshot is still emitted for the Python
  paper trader until Phase D ships (it'll then read CH directly).

Multi-window scoring (matches each metric's natural stability):
  Devs:   5-day rolling   — devs degrade fast; need fresh signal
  KOLs:   30-day rolling  — identities are stable; need samples (≥20/KOL)
  Pairs:  14-day rolling  — compromise

Incremental scan: scan_state.last_scanned_block determines where to resume.
  First run: full 30d scan (~30-40 min, ~5.7M blocks).
  Subsequent: re-scans last ~1000 blocks for the event-tail (~3-5 min).

Usage:
  python3 launchpad-snipe/tools/daily_retrain.py
  python3 launchpad-snipe/tools/daily_retrain.py --days-dev 5 --days-kol 30 --days-pair 14
  python3 launchpad-snipe/tools/daily_retrain.py --full-rescan   # ignore scan_state
"""
import argparse
import json
import os
import sys
import time
from collections import defaultdict, Counter
from datetime import datetime, timedelta, timezone, date as date_cls
from typing import Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mcap_lib import (
    RPC, PROXY_MANAGER, TOPIC_PURCHASE, TOPIC_SALE,
    parse_trade, mcap_usd_from_trade, INITIAL_RESERVE, TOTAL_SUPPLY,
)
from db import get_client

JST = timezone(timedelta(hours=9))
UTC = timezone.utc
BSC_BLOCK_TIME = 0.45

# Scoring hygiene
MIN_KOL_WEIGHT_N      = 20
PAIR_SMOOTHING_PRIOR_N = 20
WASH_TRADE_MIN_TOKENS = 5
WASH_TRADE_SHARE      = 0.80
WASH_TRADE_CV         = 0.15
MIN_DEV_TOTAL_TOKENS  = 5
# attract floor REMOVED — was based on flawed entry-timing analysis. The proven
# +$102k/16-week strategy filters on hit_rate >= 0.08 inside live_paper_trade.py
# at runtime, not here. Retrain emits scores for all devs with >=5 tokens.
MIN_DEV_ATTRACT       = 0.0

# Cache: re-scan overlap to refresh recently-created tokens (their event tail
# may extend ~6min after creation, so allow 1k blocks of overlap = ~12min)
CACHE_OVERLAP_BLOCKS = 1000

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


def jst_now() -> str:
    return datetime.now(JST).strftime("%Y-%m-%d %H:%M:%S JST")


def dev_name_from(wallet: str) -> str:
    return wallet.lower().removeprefix("0x")[:4]


def block_from_ts(rpc: RPC, ts: int) -> int:
    """Full binary search [0, latest]. Reliable even with drifting block times."""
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


def get_block_times(rpc: RPC, from_block: int, to_block: int,
                    sample_every: int = 500) -> dict:
    """Sample timestamps every N blocks; linearly interpolate. Returns {block: ts}."""
    samples = list(range(from_block, to_block + 1, sample_every))
    if samples[-1] != to_block: samples.append(to_block)
    times = {}
    print(f"  Sampling {len(samples)} block timestamps...")
    for b in samples:
        r = rpc.call("eth_getBlockByNumber", [hex(b), False])
        if r.get("result"):
            times[b] = int(r["result"]["timestamp"], 16)
    sorted_b = sorted(times.keys())
    full = {}
    for i in range(len(sorted_b) - 1):
        a, b = sorted_b[i], sorted_b[i+1]
        ta, tb = times[a], times[b]
        dt = (tb - ta) / max(1, b - a)
        for blk in range(a, b + 1):
            full[blk] = int(ta + dt * (blk - a))
    full[to_block] = times[to_block]
    return full


def scan_events(rpc: RPC, from_block: int, to_block: int) -> list:
    events = []
    CHUNK = 2000
    start = from_block
    chunks_done = 0
    total_chunks = (to_block - from_block + CHUNK - 1) // CHUNK
    t0 = time.time()
    while start <= to_block:
        end = min(start + CHUNK - 1, to_block)
        try:
            logs = rpc.get_logs(PROXY_MANAGER, [[TOPIC_PURCHASE, TOPIC_SALE]],
                                start, end, max_chunk=CHUNK)
        except Exception as e:
            print(f"  [warn] chunk {start}..{end}: {e}")
            start = end + 1; continue
        for lg in logs:
            e = parse_trade(lg)
            if e: events.append(e)
        chunks_done += 1
        if chunks_done % 20 == 0 or chunks_done == total_chunks:
            elapsed = time.time() - t0
            rate = chunks_done / elapsed if elapsed > 0 else 0
            eta  = (total_chunks - chunks_done) / rate if rate > 0 else 0
            print(f"  chunk {chunks_done}/{total_chunks} blocks={start} "
                  f"events={len(events)} rate={rate:.1f}/s ETA {eta:.0f}s",
                  flush=True)
        start = end + 1
    events.sort(key=lambda e: (e["block"], e["log_index"]))
    return events


def median(lst):
    s = sorted(lst); n = len(s)
    return s[n//2] if n else 0.0


def build_token_summary(token_addr: str, events: list, block_times: dict,
                        rpc: RPC, info_cache: dict) -> Optional[dict]:
    """Build a per-token summary from its events. Returns None on error."""
    first_buy = next((e for e in events if e["is_buy"]), None)
    if not first_buy:
        return None
    dev = first_buy["actor"]
    create_block = first_buy["block"]
    create_ts = block_times.get(create_block, 0)

    # Quote type — cached per token
    if token_addr in info_cache:
        is_bnb_quote = info_cache[token_addr]
    else:
        try:
            info = rpc.get_token_info(token_addr, create_block)
            if len(info) < 12:
                return None
            is_bnb_quote = (info[2] == 0)
            info_cache[token_addr] = is_bnb_quote
        except Exception:
            return None

    bnb_px = rpc.bnb_price_usd(create_block)
    if not bnb_px:
        return None

    # Entry = first non-dev buy
    entry_ev = next((e for e in events if e["is_buy"] and e["actor"] != dev), None)
    if not entry_ev:
        # Dev only — counts as "dump" for dump_rate
        return {
            "token": token_addr, "dev": dev, "dev_name": dev_name_from(dev),
            "create_block": create_block, "create_ts": create_ts,
            "create_day_jst": datetime.fromtimestamp(create_ts, tz=UTC).astimezone(JST).date().isoformat()
                              if create_ts else None,
            "has_kol": False, "kol": None, "secs_to_kol": None,
            "entry_mcap": None, "peak_mcap": None, "final_mcap": None,
            "peak_mult": None, "is_dump": True, "is_big_dump": True,
            "n_non_dev_buys": 0,
        }

    entry_mcap = mcap_usd_from_trade(entry_ev["quote_in"], entry_ev["tokens_out"],
                                      is_bnb_quote, bnb_px)
    if not entry_mcap or entry_mcap <= 0:
        return None

    # KOL detection
    kol_name = None
    secs_to_kol = None
    for e in events:
        if e["actor"] in KOL_WALLETS and e["is_buy"]:
            kol_name = KOL_WALLETS[e["actor"]]
            secs_to_kol = (e["block"] - create_block) * BSC_BLOCK_TIME
            break

    # Peak/final
    buy_mcaps = []
    last_mcap = entry_mcap
    n_buyers = set()
    for e in events:
        mu = mcap_usd_from_trade(e["quote_in"], e["tokens_out"], is_bnb_quote, bnb_px)
        if mu is None: continue
        last_mcap = mu
        if e["is_buy"]:
            buy_mcaps.append(mu)
            if e["actor"] != dev: n_buyers.add(e["actor"])
    peak_mcap = max(buy_mcaps) if buy_mcaps else entry_mcap
    is_big_dump = (last_mcap / entry_mcap) < 0.5

    return {
        "token": token_addr, "dev": dev, "dev_name": dev_name_from(dev),
        "create_block": create_block, "create_ts": create_ts,
        "create_day_jst": datetime.fromtimestamp(create_ts, tz=UTC).astimezone(JST).date().isoformat()
                          if create_ts else None,
        "has_kol": kol_name is not None, "kol": kol_name, "secs_to_kol": secs_to_kol,
        "entry_mcap": entry_mcap, "peak_mcap": peak_mcap, "final_mcap": last_mcap,
        "peak_mult": peak_mcap / entry_mcap,
        "is_dump": (kol_name is None), "is_big_dump": is_big_dump,
        "n_non_dev_buys": len(n_buyers),
    }


# ── Cache management (ClickHouse-backed) ───────────────────────────────────
# We keep the same dict shape ({"tokens": {...}, "info_cache": {...},
# "last_scanned_block": int, "last_scanned_ts": int}) so the rest of the
# scan logic doesn't care that the underlying store is now ClickHouse.

def load_cache_from_ch(client, max_days: int) -> dict:
    """Read recent tokens + scan_state from ClickHouse into the legacy dict shape."""
    cutoff_ts = int((datetime.now(timezone.utc) - timedelta(days=max_days)).timestamp())
    rows = client.query(f"""
        SELECT
            token_addr, dev_wallet, dev_name, create_block,
            toUInt32(create_ts) AS create_ts_u,
            toString(create_day_jst) AS create_day_jst_s,
            has_kol, kol_name, secs_to_kol,
            entry_mcap, peak_mcap, final_mcap, peak_mult,
            is_dump, is_big_dump, n_non_dev_buys, is_bnb_quote
        FROM tokens_latest
        WHERE create_ts >= toDateTime({cutoff_ts})
    """).result_rows

    tokens = {}
    info_cache = {}
    for r in rows:
        addr = r[0]
        tokens[addr] = {
            "token": r[0], "dev": r[1], "dev_name": r[2],
            "create_block": int(r[3] or 0),
            "create_ts": int(r[4] or 0),
            "create_day_jst": r[5] or None,
            "has_kol": bool(r[6]), "kol": r[7],
            "secs_to_kol": (float(r[8]) if r[8] is not None else None),
            "entry_mcap":  (float(r[9])  if r[9]  is not None else None),
            "peak_mcap":   (float(r[10]) if r[10] is not None else None),
            "final_mcap":  (float(r[11]) if r[11] is not None else None),
            "peak_mult":   (float(r[12]) if r[12] is not None else None),
            "is_dump": bool(r[13]),
            "is_big_dump": bool(r[14]),
            "n_non_dev_buys": int(r[15] or 0),
        }
        if r[16] is not None:
            info_cache[addr] = bool(r[16])

    state = dict(client.query("SELECT key, value FROM scan_state FINAL").result_rows)
    return {
        "tokens": tokens,
        "info_cache": info_cache,
        "last_scanned_block": int(state.get("last_scanned_block", 0) or 0),
        "last_scanned_ts":    int(state.get("last_scanned_ts", 0) or 0),
    }


def save_cache_to_ch(client, cache: dict, dirty_token_addrs: set):
    """Upsert only the tokens that were touched this run (ReplacingMergeTree
    dedupes on next merge), plus update scan_state.
    """
    tokens = cache["tokens"]
    info_cache = cache["info_cache"]
    now_dt = datetime.now(timezone.utc)
    EPOCH_DATE = date_cls(1970, 1, 1)

    rows = []
    for addr in dirty_token_addrs:
        s = tokens.get(addr)
        if not s:
            continue
        try:
            d = (datetime.strptime(s["create_day_jst"], "%Y-%m-%d").date()
                 if s.get("create_day_jst") else EPOCH_DATE)
        except Exception:
            d = EPOCH_DATE
        rows.append((
            (addr or "").lower(),
            (s.get("dev") or "").lower(),
            s.get("dev_name") or "",
            int(s.get("create_block") or 0),
            datetime.fromtimestamp(int(s.get("create_ts") or 0), tz=timezone.utc),
            d,
            int(bool(s.get("has_kol"))),
            s.get("kol"),
            (float(s["secs_to_kol"]) if s.get("secs_to_kol") is not None else None),
            (float(s["entry_mcap"])  if s.get("entry_mcap")  is not None else None),
            (float(s["peak_mcap"])   if s.get("peak_mcap")   is not None else None),
            (float(s["final_mcap"])  if s.get("final_mcap")  is not None else None),
            (float(s["peak_mult"])   if s.get("peak_mult")   is not None else None),
            int(bool(s.get("is_dump"))),
            int(bool(s.get("is_big_dump"))),
            int(s.get("n_non_dev_buys") or 0),
            (1 if info_cache.get(addr) else 0) if addr in info_cache else None,
            now_dt,
        ))

    if rows:
        client.insert("tokens", rows, column_names=[
            "token_addr", "dev_wallet", "dev_name", "create_block",
            "create_ts", "create_day_jst", "has_kol", "kol_name",
            "secs_to_kol", "entry_mcap", "peak_mcap", "final_mcap",
            "peak_mult", "is_dump", "is_big_dump", "n_non_dev_buys",
            "is_bnb_quote", "updated_at",
        ])

    client.insert("scan_state", [
        ("last_scanned_block", str(cache.get("last_scanned_block") or 0), now_dt),
        ("last_scanned_ts",    str(cache.get("last_scanned_ts") or 0),    now_dt),
    ], column_names=["key", "value", "updated_at"])

    return len(rows)


def trim_cache(cache: dict, oldest_keep_ts: int) -> int:
    """In-memory drop only — ClickHouse keeps history, but the in-memory dict
    is bounded to the active window. Old rows in CH age out via partitioning
    (and could be TTL'd later if needed)."""
    drop = [t for t, s in cache["tokens"].items()
            if (s.get("create_ts") or 0) < oldest_keep_ts]
    for t in drop:
        del cache["tokens"][t]
    return len(drop)


def _rpc_scan_and_cache(env: dict, args, max_days: int, ch_client) -> dict:
    """RPC path: incremental on-chain scan, persisted to ClickHouse."""
    rpc_url = env.get("QUICKNODE_BSC_RPC_URL", "")
    if not rpc_url:
        print("ERROR: QUICKNODE_BSC_RPC_URL missing (needed for RPC path)")
        sys.exit(1)
    rpc = RPC(rpc_url)

    if args.full_rescan:
        cache = {"tokens": {}, "info_cache": {},
                 "last_scanned_block": 0, "last_scanned_ts": 0}
        print("  --full-rescan: ignoring scan_state, doing full scan")
    else:
        cache = load_cache_from_ch(ch_client, max_days)
    if cache.get("tokens"):
        print(f"  Loaded from ClickHouse: {len(cache['tokens'])} tokens, "
              f"last_scanned_block={cache.get('last_scanned_block')}")
    else:
        print("  No prior state — full scan")

    now = datetime.now(JST)
    oldest_needed_ts = int((now - timedelta(days=max_days)).timestamp())

    print("  Resolving block boundaries...")
    latest_block = rpc.block_number()
    oldest_block = block_from_ts(rpc, oldest_needed_ts) + 1

    last_scanned = cache.get("last_scanned_block", 0) or 0
    if last_scanned > 0 and last_scanned < latest_block:
        scan_from = max(oldest_block, last_scanned - CACHE_OVERLAP_BLOCKS)
        print(f"  Incremental: scan blocks [{scan_from}..{latest_block}] "
              f"({latest_block-scan_from+1} blocks; cached up to {last_scanned})")
    else:
        scan_from = oldest_block
        print(f"  Full scan: blocks [{scan_from}..{latest_block}] "
              f"({latest_block-scan_from+1} blocks)")

    block_times = get_block_times(rpc, scan_from, latest_block, sample_every=500)
    print("\n  Scanning events...")
    t0 = time.time()
    events = scan_events(rpc, scan_from, latest_block)
    print(f"  {len(events)} events scanned in {time.time()-t0:.0f}s")

    by_token = defaultdict(list)
    for e in events:
        by_token[e["token"]].append(e)

    info_cache = cache.get("info_cache", {})
    print(f"\n  Building summaries for {len(by_token)} tokens "
          f"(info_cache has {len(info_cache)} known)...")
    t1 = time.time()
    new_summaries = {}
    for i, (token, tev) in enumerate(by_token.items()):
        if (i+1) % 500 == 0:
            elapsed = time.time() - t1
            rate = (i+1) / elapsed if elapsed > 0 else 0
            eta = (len(by_token) - i - 1) / rate if rate > 0 else 0
            print(f"  {i+1}/{len(by_token)} processed ({elapsed:.0f}s, ETA {eta:.0f}s)",
                  flush=True)
        s = build_token_summary(token, tev, block_times, rpc, info_cache)
        if s:
            new_summaries[token] = s
    print(f"  {len(new_summaries)} valid summaries built in {time.time()-t1:.0f}s")

    cache.setdefault("tokens", {})
    dirty = set()
    for token, s in new_summaries.items():
        cache["tokens"][token] = s
        dirty.add(token)
    cache["info_cache"] = info_cache
    cache["last_scanned_block"] = latest_block
    cache["last_scanned_ts"]    = int(time.time())

    dropped = trim_cache(cache, oldest_needed_ts)
    print(f"  trimmed {dropped} in-memory stale tokens, active window now: "
          f"{len(cache['tokens'])} tokens")
    upserted = save_cache_to_ch(ch_client, cache, dirty)
    print(f"  upserted {upserted} tokens to ClickHouse + scan_state")
    return cache


# ── Scoring ─────────────────────────────────────────────────────────────────

def filter_summaries(summaries: list, days_back: int, now_jst_date) -> list:
    """Return summaries with create_day_jst within last `days_back` days."""
    cutoff = (now_jst_date - timedelta(days=days_back)).isoformat()
    out = []
    for s in summaries:
        d = s.get("create_day_jst")
        if d is not None and d >= cutoff:
            out.append(s)
    return out


def detect_wash_trade_devs(kol_rows: list) -> set:
    by_dev = defaultdict(list)
    for r in kol_rows:
        by_dev[r["dev_name"]].append(r)
    flagged = set()
    for dev, rows in by_dev.items():
        if len(rows) < WASH_TRADE_MIN_TOKENS: continue
        kols = Counter(r["kol"] for r in rows)
        top_n = kols.most_common(1)[0][1]
        share = top_n / len(rows)
        if share < WASH_TRADE_SHARE: continue
        pms = [r["peak_mult"] for r in rows]
        cv = (max(pms) - min(pms)) / (sum(pms)/len(pms)) if sum(pms) else 0
        if cv <= WASH_TRADE_CV:
            flagged.add(dev)
    return flagged


def compute_kol_weights(kol_summaries: list) -> tuple[dict, float]:
    by_kol = defaultdict(list)
    for r in kol_summaries:
        by_kol[r["kol"]].append(r["peak_mult"])
    all_pm = [r["peak_mult"] for r in kol_summaries]
    overall = median(all_pm) if all_pm else 2.0
    weights = {}
    for kol, pms in by_kol.items():
        if len(pms) < MIN_KOL_WEIGHT_N:
            weights[kol] = 1.0
        else:
            weights[kol] = (median(pms) / overall) if overall else 1.0
    return weights, overall


def compute_dev_scores(dev_summaries: list, washers: set) -> dict:
    by_dev = defaultdict(list)
    for r in dev_summaries:
        if r["dev_name"] in washers: continue
        by_dev[r["dev_name"]].append(r)
    scores = {}
    for dev, drows in by_dev.items():
        if len(drows) < MIN_DEV_TOTAL_TOKENS: continue
        n_kol = sum(1 for d in drows if d["has_kol"])
        attract = n_kol / len(drows)
        # Drop devs with too-low KOL attract rate. Their high score (driven by
        # one outlier KOL token) is a lottery, not a signal.
        if attract < MIN_DEV_ATTRACT: continue
        kol_pms = [d["peak_mult"] for d in drows if d["has_kol"] and d["peak_mult"]]
        med_pm = median(kol_pms) if kol_pms else 1.0
        dump_rows = [d for d in drows if d["is_dump"]]
        dump_big = sum(1 for d in dump_rows if d["is_big_dump"])
        dump_rate = (dump_big / len(dump_rows)) if dump_rows else 0.0
        scores[dev] = {
            "n_total": len(drows), "n_kol": n_kol,
            "attract": attract, "med_pm": med_pm, "dump_rate": dump_rate,
            "score": attract * med_pm * (1 - dump_rate),
        }
    return scores


def compute_pair_scores(pair_summaries: list, dev_scores: dict, kol_weights: dict,
                        global_med: float) -> dict:
    by_pair = defaultdict(list)
    for r in pair_summaries:
        if not r["has_kol"]: continue
        by_pair[(r["dev_name"], r["kol"])].append(r["peak_mult"])
    pairs = {}
    for (dev, kol), pms in by_pair.items():
        n = len(pms)
        obs = median(pms)
        dev_med = dev_scores.get(dev, {}).get("med_pm", global_med)
        kw = kol_weights.get(kol, 1.0)
        prior = dev_med * kw
        alpha = n / (n + PAIR_SMOOTHING_PRIOR_N)
        pairs[(dev, kol)] = {
            "n": n, "observed_med": obs, "prior": prior,
            "smoothed": alpha * obs + (1 - alpha) * prior,
            "confidence": alpha,
        }
    return pairs


# ── Main ────────────────────────────────────────────────────────────────────

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days-dev",  type=int, default=5)
    ap.add_argument("--days-kol",  type=int, default=30)
    ap.add_argument("--days-pair", type=int, default=14)
    ap.add_argument("--days", type=int, default=None,
                    help="Legacy: sets all three windows (overrides per-feature)")
    ap.add_argument("--full-rescan", action="store_true",
                    help="Ignore scan_state and do a full 30d rescan from scratch")
    ap.add_argument("--output", default="/home/kyi/LuminaV2/onchain/watchlist_DAILY.json",
                    help="JSON watchlist (Phase D fallback; will be removed once "
                         "live_paper_trade.py reads CH directly)")
    args = ap.parse_args()

    if args.days:
        args.days_dev = args.days_kol = args.days_pair = args.days
    max_days = max(args.days_dev, args.days_kol, args.days_pair)

    env = load_env()
    ch_client = get_client()

    print(f"\n=== Daily Retrain — {jst_now()} ===")
    print(f"Windows: dev={args.days_dev}d  kol={args.days_kol}d  pair={args.days_pair}d  "
          f"(max={max_days}d)")
    print(f"Source:  RPC (on-chain)   Storage: ClickHouse @ "
          f"{ch_client.server_version}")

    now = datetime.now(JST)
    now_date = now.date()

    cache = _rpc_scan_and_cache(env, args, max_days, ch_client)

    # ── Compute scores ──────────────────────────────────────────────────────
    all_summaries = list(cache["tokens"].values())
    dev_summaries  = filter_summaries(all_summaries, args.days_dev,  now_date)
    kol_summaries_full = filter_summaries(all_summaries, args.days_kol, now_date)
    kol_summaries  = [r for r in kol_summaries_full if r["has_kol"]]
    pair_summaries_full = filter_summaries(all_summaries, args.days_pair, now_date)
    pair_summaries = [r for r in pair_summaries_full if r["has_kol"]]

    print(f"\nScoring scopes:")
    print(f"  dev  ({args.days_dev}d): {len(dev_summaries)} tokens")
    print(f"  kol  ({args.days_kol}d): {len(kol_summaries)} KOL tokens / "
          f"{len(kol_summaries_full)} total")
    print(f"  pair ({args.days_pair}d): {len(pair_summaries)} KOL tokens")

    # Wash-trade detection on dev window
    washers = detect_wash_trade_devs([r for r in dev_summaries if r["has_kol"]])
    if washers:
        print(f"\n!!! WASH-TRADE DETECTION: {sorted(washers)}")

    # Compute
    kol_weights, global_med = compute_kol_weights(kol_summaries)
    dev_scores = compute_dev_scores(dev_summaries, washers)
    pair_scores = compute_pair_scores(pair_summaries, dev_scores, kol_weights, global_med)

    # ── Report ──────────────────────────────────────────────────────────────
    print(f"\n=== KOL weights (sorted by value) ===")
    print(f"  {'kol':<4} {'n':>5} {'median':>8} {'weight':>7}  note")
    by_kol = defaultdict(list)
    for r in kol_summaries:
        by_kol[r["kol"]].append(r["peak_mult"])
    for kol, w in sorted(kol_weights.items(), key=lambda x: -x[1]):
        n = len(by_kol[kol])
        note = "(neutral n<20)" if n < MIN_KOL_WEIGHT_N else ""
        print(f"  {kol:<4} {n:>5} {median(by_kol[kol]):>8.2f} {w:>7.3f}  {note}")
    print(f"  (global median = {global_med:.2f})")

    print(f"\n=== Top devs (top 20 by score) ===")
    print(f"  {'dev':<6} {'n_tot':>5} {'n_kol':>5} {'attract':>8} {'med_pm':>7} {'dump%':>6} {'score':>7}")
    for dev, s in sorted(dev_scores.items(), key=lambda x: -x[1]["score"])[:20]:
        print(f"  {dev:<6} {s['n_total']:>5} {s['n_kol']:>5} {s['attract']:>8.3f} "
              f"{s['med_pm']:>7.2f} {s['dump_rate']*100:>5.1f}% {s['score']:>7.3f}")

    print(f"\n=== Top pairs (n>=3) ===")
    pair_list = [(p, s) for p, s in pair_scores.items() if s["n"] >= 3]
    pair_list.sort(key=lambda x: -x[1]["smoothed"])
    print(f"  {'dev':<6} {'kol':<4} {'n':>4} {'obs':>6} {'prior':>6} {'smooth':>7} {'conf':>5}")
    for (dev, kol), s in pair_list[:20]:
        print(f"  {dev:<6} {kol:<4} {s['n']:>4} {s['observed_med']:>6.2f} "
              f"{s['prior']:>6.2f} {s['smoothed']:>7.2f} {s['confidence']:>5.2f}")

    # ── Write scores to ClickHouse ──────────────────────────────────────────
    now_dt = datetime.now(timezone.utc)

    # Per-KOL median (used by kol_weights table) and per-KOL n_samples
    kol_n      = {k: len(v) for k, v in by_kol.items()}
    kol_median = {k: median(v) for k, v in by_kol.items()}

    dev_rows = [
        (dev,
         int(s["n_total"]), int(s["n_kol"]),
         float(s["attract"]), float(s["med_pm"]),
         float(s["dump_rate"]), float(s["score"]),
         int(args.days_dev), now_dt)
        for dev, s in dev_scores.items()
    ]
    kol_rows = [
        (kol,
         int(kol_n.get(kol, 0)),
         float(kol_median.get(kol, 0.0)),
         float(w),
         int(args.days_kol), now_dt)
        for kol, w in kol_weights.items()
    ]
    pair_rows = [
        (dev, kol,
         int(s["n"]), float(s["observed_med"]),
         float(s["prior"]), float(s["smoothed"]), float(s["confidence"]),
         int(args.days_pair), now_dt)
        for (dev, kol), s in pair_scores.items()
    ]

    if dev_rows:
        ch_client.insert("dev_scores", dev_rows, column_names=[
            "dev_name","n_total","n_kol","attract","med_pm","dump_rate",
            "score","days_window","computed_at"])
    if kol_rows:
        ch_client.insert("kol_weights", kol_rows, column_names=[
            "kol_name","n_samples","median_peak_mult","weight",
            "days_window","computed_at"])
    if pair_rows:
        ch_client.insert("pair_scores", pair_rows, column_names=[
            "dev_name","kol_name","n","observed_med","prior","smoothed",
            "confidence","days_window","computed_at"])
    print(f"\n✓ Scores written to ClickHouse: "
          f"{len(dev_rows)} devs, {len(kol_rows)} KOLs, {len(pair_rows)} pairs")

    # ── Also write JSON watchlist (Phase D fallback) ────────────────────────
    watchlist = {
        "kol_weights": kol_weights,
        "dev_scores":  dev_scores,
        "pair_scores": {f"{d}|{k}": v for (d, k), v in pair_scores.items()},
        "global_median_peak_mult": global_med,
        "trained_on": {
            "days_dev":  args.days_dev,
            "days_kol":  args.days_kol,
            "days_pair": args.days_pair,
            "timestamp": jst_now(),
            "n_dev_window_tokens":  len(dev_summaries),
            "n_kol_window_tokens":  len(kol_summaries),
            "n_pair_window_tokens": len(pair_summaries),
            "wash_trade_devs_removed": sorted(washers),
        },
    }
    with open(args.output, "w") as f:
        json.dump(watchlist, f, indent=2)
    print(f"✓ Watchlist JSON (back-compat): {args.output}")


if __name__ == "__main__":
    main()
