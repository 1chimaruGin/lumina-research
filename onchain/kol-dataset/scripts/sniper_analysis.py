#!/usr/bin/env python3
"""
Sniper analysis for KOL C and D.

Finds tokens they bought within N blocks of creation with entry mcap < threshold.
Joins with outcome labels (peak_x, graduated) for win-rate analysis.

Output: data/analysis/sniper_cd.csv

Usage:
    python3 scripts/sniper_analysis.py [--max-blocks 20] [--max-mcap 8000] [--kols C,D]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Optional

ROOT   = Path(__file__).parent.parent
CONFIG = ROOT / "config"
RAW    = ROOT / "data" / "raw"
OUT    = ROOT / "data" / "analysis"
sys.path.insert(0, str(CONFIG))

from env import load_env
load_env()

RPC_URL        = os.environ.get("QUICK_NODE_BSC_RPC", "")
PROXY_MANAGER  = "0x5c952063c7fc8610ffdb798152d69f0b9550762b"
TOPIC_PURCHASE = "0x7db52723a3b2cdd6164364b3b766e65e540d7be48ffa89582956d8eaebe62942"
TOPIC_SALE     = "0x0a5575b3648bae2210cee56bf33254cc1ddfbc7bf637c0af2ac18b14fb1bae19"
VIRTUAL_BNB    = 4.34

import urllib.request
import urllib.error

_rpc_id = 0

def rpc_call(method: str, params: list) -> dict:
    global _rpc_id
    _rpc_id += 1
    payload = json.dumps({
        "jsonrpc": "2.0", "id": _rpc_id,
        "method": method, "params": params
    }).encode()
    for attempt in range(4):
        try:
            req = urllib.request.Request(
                RPC_URL, data=payload,
                headers={"Content-Type": "application/json"}, method="POST"
            )
            with urllib.request.urlopen(req, timeout=20) as resp:
                return json.loads(resp.read())
        except Exception as e:
            if attempt == 3:
                raise
            time.sleep(1.5 * (attempt + 1))
    return {}


def bc_mcap(funds_bnb: float, bnb_price: float) -> float:
    return ((VIRTUAL_BNB + funds_bnb) ** 2 / VIRTUAL_BNB) * bnb_price


def get_mcap_at_block(token_addr: str, at_block: int, bnb_price: float,
                      create_block: int) -> float:
    """Fetch PROXY_MANAGER events [create_block, at_block] for this token.
    Returns bc_mcap at or just before at_block.
    """
    hex_token = "0x" + token_addr.replace("0x", "").lower().zfill(64)
    # If buying at create_block or 1 block after, mcap ≈ virtual only
    search_start = max(create_block - 2, create_block)
    search_end   = at_block + 1  # +1 to include at_block itself

    params = [{
        "fromBlock": hex(search_start),
        "toBlock":   hex(search_end),
        "address":   PROXY_MANAGER,
        "topics": [
            [TOPIC_PURCHASE, TOPIC_SALE],
            hex_token,
        ],
    }]
    resp = rpc_call("eth_getLogs", params)
    logs = resp.get("result") or []

    funds_bnb = 0.0
    last_block = 0
    for log in logs:
        blk = int(log["blockNumber"], 16)
        if blk > at_block:
            break
        data = log.get("data", "0x")[2:]
        if len(data) >= 256:
            total_funds_raw = int(data[224:256], 16)
            funds_bnb = total_funds_raw / 1e18
        last_block = blk

    return bc_mcap(funds_bnb, bnb_price)


def load_peaks() -> dict[str, dict]:
    """Load outcome labels from signals_peaks.jsonl."""
    out: dict[str, dict] = {}
    peaks_path = RAW / "signals_peaks.jsonl"
    if not peaks_path.exists():
        return out
    with open(peaks_path) as f:
        for line in f:
            s = line.strip()
            if not s: continue
            r = json.loads(s)
            out[r["token_address"].lower()] = {
                "peak_x":    r.get("peak_x", 0.0),
                "hit_1_5x":  r.get("hit_1_5x", 0),
                "hit_2_0x":  r.get("hit_2_0x", r.get("hit_2x", 0)),
                "hit_3_0x":  r.get("hit_3_0x", r.get("hit_3x", 0)),
                "graduated": r.get("graduated", False),
            }
    return out


def load_enriched() -> dict[str, dict]:
    """Load create_block + bnb_price + all_kol_buys per token."""
    out: dict[str, dict] = {}
    path = RAW / "signals_enriched.jsonl"
    if not path.exists():
        return out
    with open(path) as f:
        for line in f:
            s = line.strip()
            if not s: continue
            r = json.loads(s)
            out[r["token_address"].lower()] = {
                "create_block": r.get("create_block", 0),
                "bnb_price":    r.get("bnb_price_usd", 600.0),
                "kol1_name":    r.get("kol1_name", ""),
                "entry_mcap":   r.get("entry_mcap_usd", 0.0),
                "token_name":   r.get("token_name", ""),
                "all_kol_buys": r.get("all_kol_buys", []),
            }
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-blocks", type=int, default=20,
                    help="Max blocks after token creation (default 20)")
    ap.add_argument("--max-mcap",   type=float, default=8000.0,
                    help="Max entry mcap USD (default 8000)")
    ap.add_argument("--kols", default="C,D",
                    help="Comma-separated KOL names to analyze (default C,D)")
    ap.add_argument("--no-rpc", action="store_true",
                    help="Skip RPC mcap fetch; use approximation from birth mcap")
    args = ap.parse_args()

    target_kols = [k.strip() for k in args.kols.split(",")]
    print(f"Analyzing KOL(s): {target_kols}  max_blocks={args.max_blocks}  max_mcap=${args.max_mcap:,.0f}")

    enriched = load_enriched()
    peaks    = load_peaks()
    print(f"Enriched tokens: {len(enriched)}  Peak labels: {len(peaks)}")

    # Collect candidate buys from kol_trades files
    candidates: list[dict] = []
    for kol_name in target_kols:
        f_path = RAW / f"kol_trades_{kol_name}.jsonl"
        if not f_path.exists():
            print(f"WARNING: {f_path} not found")
            continue
        with open(f_path) as fh:
            for line in fh:
                s = line.strip()
                if not s: continue
                t = json.loads(s)
                addr = t["token_address"].lower()
                buy_block = int(t["block_number"])
                info = enriched.get(addr)
                if not info or not info["create_block"]:
                    continue  # no create_block data
                create_block = info["create_block"]
                delta = buy_block - create_block
                if delta < 0 or delta > args.max_blocks:
                    continue
                candidates.append({
                    "kol_name":    kol_name,
                    "token":       addr,
                    "token_name":  info["token_name"],
                    "buy_block":   buy_block,
                    "create_block": create_block,
                    "blocks_after": delta,
                    "bnb_price":   info["bnb_price"],
                    "kol1_name":   info["kol1_name"],
                    "entry_mcap_kol1": info["entry_mcap"],
                    "all_kol_buys": info["all_kol_buys"],
                })

    print(f"Candidates within {args.max_blocks} blocks: {len(candidates)}")

    # De-duplicate: one entry per (kol, token) — earliest buy
    seen: dict[tuple, dict] = {}
    for c in candidates:
        key = (c["kol_name"], c["token"])
        if key not in seen or c["buy_block"] < seen[key]["buy_block"]:
            seen[key] = c
    candidates = list(seen.values())
    print(f"After dedup: {len(candidates)}")

    # Fetch entry mcap via RPC (unless --no-rpc)
    OUT.mkdir(parents=True, exist_ok=True)
    rows: list[dict] = []

    for i, c in enumerate(candidates):
        if args.no_rpc:
            entry_mcap = bc_mcap(0.0, c["bnb_price"])  # birth mcap approx
        else:
            try:
                entry_mcap = get_mcap_at_block(
                    c["token"], c["buy_block"], c["bnb_price"], c["create_block"]
                )
            except Exception as e:
                print(f"  RPC error {c['token'][:10]}: {e}")
                entry_mcap = bc_mcap(0.0, c["bnb_price"])

        if entry_mcap > args.max_mcap:
            continue

        # Other KOLs who also bought (excluding the target KOL)
        other_kols = [b["name"] for b in c["all_kol_buys"] if b["name"] != c["kol_name"]]

        outcome = peaks.get(c["token"], {})
        rows.append({
            "kol_name":      c["kol_name"],
            "token":         c["token"],
            "token_name":    c["token_name"],
            "create_block":  c["create_block"],
            "buy_block":     c["buy_block"],
            "blocks_after":  c["blocks_after"],
            "entry_mcap":    round(entry_mcap, 0),
            "bnb_price":     round(c["bnb_price"], 2),
            "also_bought_by": "|".join(other_kols),
            "kol_count_signal": len(c["all_kol_buys"]),
            "peak_x":        outcome.get("peak_x", ""),
            "hit_1_5x":      outcome.get("hit_1_5x", ""),
            "hit_2_0x":      outcome.get("hit_2_0x", ""),
            "hit_3_0x":      outcome.get("hit_3_0x", ""),
            "graduated":     outcome.get("graduated", ""),
        })

        if (i + 1) % 25 == 0:
            print(f"  [{i+1}/{len(candidates)}] processed")

    print(f"\n=== RESULTS: {len(rows)} sniper entries (entry_mcap < ${args.max_mcap:,.0f}) ===")

    if not rows:
        print("No results.")
        return

    # Write CSV
    csv_path = OUT / "sniper_cd.csv"
    headers = list(rows[0].keys())
    with open(csv_path, "w") as f:
        f.write(",".join(headers) + "\n")
        for r in rows:
            def fmt(v):
                s = str(v)
                if "," in s or '"' in s:
                    s = '"' + s.replace('"', '""') + '"'
                return s
            f.write(",".join(fmt(r[h]) for h in headers) + "\n")

    print(f"→ {csv_path}")

    # Summary stats
    rows_with_outcome = [r for r in rows if r["peak_x"] != ""]
    n_labeled = len(rows_with_outcome)
    n_total   = len(rows)
    print(f"\nLabeled (have peak outcome): {n_labeled}/{n_total}")

    if n_labeled:
        def rate(key): return sum(1 for r in rows_with_outcome if r.get(key) == 1) / n_labeled
        avg_peak = sum(float(r["peak_x"]) for r in rows_with_outcome) / n_labeled
        print(f"  avg peak_x:  {avg_peak:.2f}")
        print(f"  hit 1.5x:    {rate('hit_1_5x'):.0%}  ({sum(1 for r in rows_with_outcome if r.get('hit_1_5x')==1)}/{n_labeled})")
        print(f"  hit 2.0x:    {rate('hit_2_0x'):.0%}  ({sum(1 for r in rows_with_outcome if r.get('hit_2_0x')==1)}/{n_labeled})")
        print(f"  hit 3.0x:    {rate('hit_3_0x'):.0%}  ({sum(1 for r in rows_with_outcome if r.get('hit_3_0x')==1)}/{n_labeled})")
        grad = sum(1 for r in rows_with_outcome if r.get("graduated"))
        print(f"  graduated:   {grad/n_labeled:.0%}  ({grad}/{n_labeled})")

    # Per-KOL breakdown
    print("\nPer-KOL:")
    for kol in target_kols:
        krows = [r for r in rows if r["kol_name"] == kol]
        klabeled = [r for r in krows if r["peak_x"] != ""]
        print(f"  KOL {kol}: {len(krows)} sniper buys  "
              f"({len(klabeled)} labeled)  "
              + (f"avg_peak={sum(float(r['peak_x']) for r in klabeled)/len(klabeled):.2f}  "
                 f"1.5x={sum(1 for r in klabeled if r.get('hit_1_5x')==1)/len(klabeled):.0%}  "
                 f"2.0x={sum(1 for r in klabeled if r.get('hit_2_0x')==1)/len(klabeled):.0%}"
                 if klabeled else "no labels"))

    # Block delta histogram
    print(f"\nBlocks-after-creation histogram:")
    from collections import Counter
    hist = Counter(r["blocks_after"] for r in rows)
    for k in sorted(hist.keys()):
        print(f"  {k:3d}: {'#'*hist[k]:30s} {hist[k]}")

    # Tokens with NO second KOL (pure solo snipe)
    solo = [r for r in rows if not r["also_bought_by"]]
    print(f"\nSolo snipes (no other KOL ever bought): {len(solo)}/{n_total}")


if __name__ == "__main__":
    main()
