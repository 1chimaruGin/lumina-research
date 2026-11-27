#!/usr/bin/env python3
"""
Fetch peak/low outcome labels for solo sniper tokens (not in final dataset).
Uses same global-batch getLogs approach as 04_compute_peaks.py.

Input:  data/analysis/sniper_all_cd.csv  (rows with peak_x == "" = unlabeled)
Output: data/analysis/sniper_all_cd.csv  (updated in-place with peak labels)
Cache:  data/raw/_sniper_peaks_cache.json

Usage:
    python3 scripts/sniper_peak_labels.py [--max-entry-mcap 9000]
"""
from __future__ import annotations
import argparse, csv, json, os, sys, time, urllib.request
from pathlib import Path
from datetime import date, timedelta

ROOT   = Path(__file__).parent.parent
RAW    = ROOT / "data" / "raw"
OUT    = ROOT / "data" / "analysis"
CONFIG = ROOT / "config"
CACHE_FILE = RAW / "_sniper_peaks_cache.json"
sys.path.insert(0, str(CONFIG))
from env import load_env
load_env()

RPC_URL   = os.environ.get("QUICK_NODE_BSC_RPC", "")
PROXY     = "0x5c952063c7fc8610FFDB798152D69F0B9550762b"
PURCHASE  = "0x7db52723a3b2cdd6164364b3b766e65e540d7be48ffa89582956d8eaebe62942"
SALE      = "0x0a5575b3648bae2210cee56bf33254cc1ddfbc7bf637c0af2ac18b14fb1bae19"
VIRTUAL   = 4.34
CHUNK     = 9000
BLOCKS_PER_DAY = 190_887
REF_BLOCK = 90_715_325
REF_DATE  = date(2026, 4, 5)
_rpc_id   = 0


def rpc(method, params):
    global _rpc_id; _rpc_id += 1
    payload = json.dumps({"jsonrpc":"2.0","id":_rpc_id,"method":method,"params":params}).encode()
    for att in range(4):
        try:
            req = urllib.request.Request(
                RPC_URL, data=payload,
                headers={"Content-Type":"application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=25) as r:
                return json.loads(r.read()).get("result")
        except Exception:
            if att == 3: return None
            time.sleep(1.5 * (att + 1))


def bc_mcap(funds, bnb_price):
    return ((VIRTUAL + funds) ** 2 / VIRTUAL) * bnb_price


def bnb_for_block(blk, bnb_prices):
    d = REF_DATE + timedelta(days=round((blk - REF_BLOCK) / BLOCKS_PER_DAY))
    for dd in [0, 1, -1, 2, -2]:
        k = (d + timedelta(days=dd)).isoformat()
        if k in bnb_prices: return bnb_prices[k]
    return 600.0


def scan_peaks_batch(tokens: dict[str, dict], top_block: int,
                     bnb_prices: dict, scan_days: float = 7.0) -> dict[str, dict]:
    """
    Global batch scan: one getLogs pass per CHUNK blocks, distribute events to tokens.
    tokens: {addr_lower -> {kol2_block, entry_mcap, bnb_price}}
    Returns: {addr_lower -> {peak_mcap, low_mcap, peak_x, low_x, 2x, 3x, 5x, 10x, 20x}}
    """
    scan_blocks = int(scan_days * BLOCKS_PER_DAY)
    global_start = min(t["kol2_block"] for t in tokens.values())
    global_end   = min(top_block, max(t["kol2_block"] for t in tokens.values()) + scan_blocks)

    # Build lookup: token_lower -> (scan_end, entry_mcap, bnb_price, [mcaps])
    data: dict[str, dict] = {
        addr: {
            "scan_end":   min(top_block, info["kol2_block"] + scan_blocks),
            "entry_mcap": info["entry_mcap"],
            "bnb_price":  info["bnb_price"],
            "mcaps":      [],
            "max_funds":  0.0,
        }
        for addr, info in tokens.items()
    }

    total_chunks = (global_end - global_start) // CHUNK + 1
    print(f"  Scanning {global_start}→{global_end}  ({total_chunks} chunks, {len(tokens)} tokens)")

    for chunk_i, cur in enumerate(range(global_start, global_end + 1, CHUNK), 1):
        end = min(cur + CHUNK - 1, global_end)
        logs = rpc("eth_getLogs", [{
            "fromBlock": hex(cur), "toBlock": hex(end),
            "address":   PROXY,
            "topics":    [[PURCHASE, SALE]],
        }]) or []

        for l in logs:
            raw = l.get("data", "")[2:]
            if len(raw) < 512: continue
            addr = raw[24:64].lower()
            if addr not in data: continue
            blk = int(l["blockNumber"], 16)
            if blk > data[addr]["scan_end"]: continue
            tf = int(raw[448:512], 16) / 1e18
            if tf > 30.0: continue
            bnb = data[addr]["bnb_price"]
            mc  = bc_mcap(tf, bnb)
            data[addr]["mcaps"].append(mc)
            if tf > data[addr]["max_funds"]:
                data[addr]["max_funds"] = tf

        if chunk_i % 100 == 0:
            print(f"    [{chunk_i}/{total_chunks}] chunks")
        time.sleep(0.03)

    results = {}
    for addr, d in data.items():
        mcaps = d["mcaps"]
        entry = d["entry_mcap"]
        if not mcaps or entry <= 0:
            results[addr] = None
            continue
        peak  = max(mcaps)
        low   = min(mcaps)
        px    = round(peak / entry, 2)
        lx    = round(low  / entry, 2)
        results[addr] = {
            "peak_mcap": round(peak),
            "low_mcap":  round(low),
            "peak_x":    px,
            "low_x":     lx,
            "2x":  1 if px >= 2  else 0,
            "3x":  1 if px >= 3  else 0,
            "5x":  1 if px >= 5  else 0,
            "10x": 1 if px >= 10 else 0,
            "20x": 1 if px >= 20 else 0,
        }
    return results


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-entry-mcap", type=float, default=9000.0)
    args = ap.parse_args()

    csv_path = OUT / "sniper_all_cd.csv"
    if not csv_path.exists():
        print(f"ERROR: {csv_path} not found. Run sniper_all_kols.py first.")
        sys.exit(1)

    rows = list(csv.DictReader(open(csv_path)))
    bnb_prices = json.loads((RAW / "_bnb_prices_daily.json").read_text()) \
        if (RAW / "_bnb_prices_daily.json").exists() else {}

    cache: dict = json.loads(CACHE_FILE.read_text()) if CACHE_FILE.exists() else {}

    # Identify unlabeled rows within entry_mcap filter
    unlabeled: dict[str, dict] = {}
    for r in rows:
        try:
            em = float(r["entry_mcap"]) if r["entry_mcap"] else 0
        except: em = 0
        if em <= 0 or em > args.max_entry_mcap: continue
        if r["peak_x"] and r["peak_x"] != "":  continue  # already labeled
        addr = r["token"].lower().replace("0x","")
        if addr in cache: continue
        # get buy_block from sniper cache
        cb_cache_file = RAW / "_sniper_create_block_cache.json"
        if cb_cache_file.exists():
            cb_data = json.loads(cb_cache_file.read_text())
        else:
            cb_data = {}

        buy_block = 0
        for k, v in cb_data.items():
            if k.startswith(r["token"].lower()) and isinstance(v, dict):
                buy_block = v.get("create_block", 0)
                break
        if not buy_block:
            buy_block = int(r.get("buy_block", 0) or 0)

        # actual signal block = the buy block stored in the sniper csv kol2_buy
        # use buy_block from sniper cache key format: "{addr}_{buy_block}"
        # find matching key
        token_lower = r["token"].lower()
        kol2_block = 0
        if cb_cache_file.exists():
            for k in cb_data:
                if k.startswith(token_lower + "_"):
                    parts = k.split("_")
                    if len(parts) >= 2:
                        try:
                            bb = int(parts[-1])
                            if kol2_block == 0 or bb > kol2_block:
                                kol2_block = bb
                        except: pass

        if not kol2_block:
            continue

        bnb = bnb_for_block(kol2_block, bnb_prices)
        unlabeled[addr] = {
            "kol2_block":  kol2_block,
            "entry_mcap":  em,
            "bnb_price":   bnb,
        }

    print(f"Rows in CSV:      {len(rows)}")
    print(f"Unlabeled (<\${args.max_entry_mcap:,.0f}): {len(unlabeled)}")

    if unlabeled:
        # Get current top block
        top_block = int(rpc("eth_blockNumber", []) or hex(REF_BLOCK), 16)
        print(f"Top block: {top_block}")

        # Batch scan
        results = scan_peaks_batch(unlabeled, top_block, bnb_prices, scan_days=7.0)
        CACHE_FILE.write_text(json.dumps({**cache, **{k: v for k, v in results.items()}}))
        cache.update(results)
    else:
        print("No new tokens to scan — applying cache to CSV.")

    # Merge: cache covers both previously cached and newly scanned tokens
    merged = cache

    # Update CSV rows
    fields = list(rows[0].keys())
    for r in rows:
        addr = r["token"].lower().replace("0x","")
        if addr in merged and merged[addr]:
            res = merged[addr]
            r["peak_mcap"] = res["peak_mcap"]
            r["low_mcap"]  = res["low_mcap"]
            r["peak_x"]    = res["peak_x"]
            r["low_x"]     = res["low_x"]
            r["2x"]  = res["2x"]
            r["3x"]  = res["3x"]
            r["5x"]  = res["5x"]
            r["10x"] = res["10x"]
            r["20x"] = res["20x"]

    with open(csv_path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)

    # Summary
    filtered = [r for r in rows if float(r["entry_mcap"] or 0) <= args.max_entry_mcap and float(r["entry_mcap"] or 0) > 0]
    labeled  = [r for r in filtered if r.get("peak_x") not in ("", None)]
    n = len(labeled)
    print(f"\n=== entry_mcap < \${args.max_entry_mcap:,.0f}: {len(filtered)} rows  ({n} labeled) ===")
    if n:
        pxs = [float(r["peak_x"]) for r in labeled]
        med = sorted(pxs)[n//2]
        print(f"median peak_x: {med:.2f}x")
        for t, k in [(2,"2x"),(3,"3x"),(5,"5x"),(10,"10x"),(20,"20x")]:
            cnt = sum(1 for r in labeled if int(r.get(k,0) or 0))
            print(f"  {k}: {cnt}/{n} = {cnt/n:.0%}")

    solo   = [r for r in labeled if r.get("multi_kol") == "0"]
    multi  = [r for r in labeled if r.get("multi_kol") == "1"]
    if solo:
        pxs = [float(r["peak_x"]) for r in solo]
        med = sorted(pxs)[len(solo)//2]
        h5  = sum(1 for r in solo if int(r.get("5x",0) or 0)) / len(solo)
        print(f"\nSolo only:  n={len(solo)}  median={med:.2f}x  5x={h5:.0%}")
    if multi:
        pxs = [float(r["peak_x"]) for r in multi]
        med = sorted(pxs)[len(multi)//2]
        h5  = sum(1 for r in multi if int(r.get("5x",0) or 0)) / len(multi)
        print(f"Multi-KOL:  n={len(multi)}  median={med:.2f}x  5x={h5:.0%}")


if __name__ == "__main__":
    main()
