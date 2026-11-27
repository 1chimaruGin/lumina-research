#!/usr/bin/env python3
"""
Sniper analysis for KOL C and D — ALL their buys (solo + multi-KOL).

For each token C/D bought within --max-blocks of creation:
  - Fetches create_block via RPC (scan 30 blocks before buy, match token in data[24:64])
  - Computes real entry mcap from totalFunds (data[448:512]) at buy block
  - Excludes non-standard tokens (totalFunds > 30 BNB = not a bonding curve)
  - Joins peak/low outcomes from final dataset where available
  - Marks whether other KOLs joined later

Output: data/analysis/sniper_all_cd.csv
Cache:  data/raw/_sniper_create_block_cache.json  (resume-safe)

Usage:
    python3 scripts/sniper_all_kols.py [--max-blocks 20] [--kols C,D]
"""
from __future__ import annotations
import argparse, json, os, sys, time, urllib.request, csv
from pathlib import Path
from datetime import date, timedelta

ROOT   = Path(__file__).parent.parent
CONFIG = ROOT / "config"
RAW    = ROOT / "data" / "raw"
OUT    = ROOT / "data" / "analysis"
CACHE_FILE = RAW / "_sniper_create_block_cache.json"
sys.path.insert(0, str(CONFIG))
from env import load_env
load_env()

RPC_URL   = os.environ.get("QUICK_NODE_BSC_RPC", "")
PROXY     = "0x5c952063c7fc8610FFDB798152D69F0B9550762b"
PURCHASE  = "0x7db52723a3b2cdd6164364b3b766e65e540d7be48ffa89582956d8eaebe62942"
SALE      = "0x0a5575b3648bae2210cee56bf33254cc1ddfbc7bf637c0af2ac18b14fb1bae19"
VIRTUAL   = 4.34
MAX_BC    = 30.0   # real curve caps at 26.4 BNB; > 30 = non-standard
_rpc_id   = 0

def rpc(method, params):
    global _rpc_id; _rpc_id += 1
    payload = json.dumps({"jsonrpc":"2.0","id":_rpc_id,"method":method,"params":params}).encode()
    for att in range(4):
        try:
            req = urllib.request.Request(
                RPC_URL, data=payload,
                headers={"Content-Type":"application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read()).get("result")
        except Exception:
            if att == 3: return None
            time.sleep(1.5 * (att + 1))


def get_create_and_entry(token: str, buy_block: int, bnb_price: float):
    """
    Scan PROXY_MANAGER events in [buy_block-30, buy_block].
    Match events where data[24:64] == token.
    Returns (create_block, entry_mcap) or (None, None) if non-standard / not found.
    """
    token_lower = token.lower().replace("0x", "")
    logs = rpc("eth_getLogs", [{
        "fromBlock": hex(max(0, buy_block - 30)),
        "toBlock":   hex(buy_block),
        "address":   PROXY,
        "topics":    [[PURCHASE, SALE]],
    }]) or []

    create_block = None
    last_funds   = 0.0
    for l in logs:
        data = l.get("data", "")[2:]
        if len(data) < 512: continue
        if data[24:64].lower() != token_lower: continue
        blk = int(l["blockNumber"], 16)
        tf  = int(data[448:512], 16) / 1e18
        if tf > MAX_BC:
            return None, None   # non-standard
        if create_block is None:
            create_block = blk  # first seen = creation block
        if blk <= buy_block:
            last_funds = tf

    if create_block is None:
        return None, None

    entry_mcap = ((VIRTUAL + last_funds) ** 2 / VIRTUAL) * bnb_price
    return create_block, entry_mcap


def load_cache():
    if CACHE_FILE.exists():
        return json.loads(CACHE_FILE.read_text())
    return {}

def save_cache(cache):
    CACHE_FILE.write_text(json.dumps(cache))


def bnb_for_block(blk, bnb_prices):
    REF_BLOCK = 90_715_325
    REF_DATE  = date(2026, 4, 5)
    d = REF_DATE + timedelta(days=round((blk - REF_BLOCK) / 190_887))
    for dd in [0, 1, -1, 2, -2]:
        k = (d + timedelta(days=dd)).isoformat()
        if k in bnb_prices:
            return bnb_prices[k]
    return 600.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-blocks", type=int, default=20)
    ap.add_argument("--kols", default="C,D")
    args = ap.parse_args()
    target_kols = [k.strip() for k in args.kols.split(",")]

    print(f"KOL(s): {target_kols}  max_blocks={args.max_blocks}")

    # ── Load reference data ────────────────────────────────────────────────────
    bnb_prices: dict = json.loads((RAW / "_bnb_prices_daily.json").read_text()) \
        if (RAW / "_bnb_prices_daily.json").exists() else {}

    # signals_enriched: source of create_block for multi-KOL tokens
    enriched: dict[str, dict] = {}
    with open(RAW / "signals_enriched.jsonl") as f:
        for line in f:
            r = json.loads(line)
            enriched[r["token_address"].lower()] = r

    # final dataset: peak/low outcomes (BNB-corrected)
    final: dict[str, dict] = {}
    fp = ROOT / "data" / "final" / "kol_dataset_300d.jsonl"
    if fp.exists():
        with open(fp) as f:
            for line in f:
                r = json.loads(line)
                final[r["token_address"].lower()] = r

    # all KOL names that are in our universe (for "also bought by" field)
    all_kol_names: set[str] = set()
    for f in RAW.glob("kol_trades_*.jsonl"):
        all_kol_names.add(f.stem.replace("kol_trades_", ""))

    # ── Collect earliest buy per (token, kol) ─────────────────────────────────
    buy_blocks: dict[tuple, int] = {}   # (addr, kol) -> earliest buy block
    token_names: dict[str, str]  = {}
    all_buyers: dict[str, set]   = {}  # addr -> set of all KOL names who bought

    for kol_name in all_kol_names:
        fpath = RAW / f"kol_trades_{kol_name}.jsonl"
        if not fpath.exists(): continue
        with open(fpath) as f:
            for line in f:
                t = json.loads(line)
                addr = t["token_address"].lower()
                blk  = int(t["block_number"])
                if addr not in all_buyers:
                    all_buyers[addr] = set()
                all_buyers[addr].add(kol_name)
                if kol_name in target_kols:
                    key = (addr, kol_name)
                    if key not in buy_blocks or blk < buy_blocks[key]:
                        buy_blocks[key] = blk
                if not token_names.get(addr):
                    token_names[addr] = t.get("token_name", "")

    # ── Load cache; compute what needs RPC ────────────────────────────────────
    # Cache stores {addr -> {"create_block": int or -1, "entry_mcap_X": float}}
    # where X is the buy_block key (different KOLs may buy at different blocks)
    cache: dict[str, dict] = load_cache()

    candidates = [
        (addr, kol, bb)
        for (addr, kol), bb in buy_blocks.items()
        if kol in target_kols
    ]

    need_rpc = []
    for addr, kol, bb in candidates:
        cache_key = f"{addr}_{bb}"
        if cache_key not in cache:
            need_rpc.append((addr, kol, bb))

    print(f"Total candidates: {len(candidates)}")
    print(f"Cached:           {len(candidates) - len(need_rpc)}")
    print(f"Need RPC:         {len(need_rpc)}")

    for i, (addr, kol, bb) in enumerate(need_rpc):
        # Use enriched create_block if available (saves 1 call direction)
        enr = enriched.get(addr)
        if enr and enr.get("create_block"):
            create_block = enr["create_block"]
            bnb = bnb_for_block(bb, bnb_prices)
            # Still need entry_mcap at bb (different from kol1/kol2 mcap in enriched)
            token_lower = addr.replace("0x", "")
            logs = rpc("eth_getLogs", [{
                "fromBlock": hex(create_block),
                "toBlock":   hex(bb),
                "address":   PROXY,
                "topics":    [[PURCHASE, SALE]],
            }]) or []
            last_funds = 0.0
            non_std = False
            for l in logs:
                data = l.get("data", "")[2:]
                if len(data) < 512: continue
                if data[24:64].lower() != token_lower: continue
                tf = int(data[448:512], 16) / 1e18
                if tf > MAX_BC: non_std = True; break
                if int(l["blockNumber"], 16) <= bb:
                    last_funds = tf
            if non_std:
                cache[f"{addr}_{bb}"] = {"create_block": -1, "entry_mcap": -1}
            else:
                em = ((VIRTUAL + last_funds) ** 2 / VIRTUAL) * bnb
                cache[f"{addr}_{bb}"] = {"create_block": create_block, "entry_mcap": em}
        else:
            bnb = bnb_for_block(bb, bnb_prices)
            cb, em = get_create_and_entry(addr, bb, bnb)
            if cb is None:
                cache[f"{addr}_{bb}"] = {"create_block": -1, "entry_mcap": -1}
            else:
                cache[f"{addr}_{bb}"] = {"create_block": cb, "entry_mcap": em}

        if (i + 1) % 50 == 0:
            save_cache(cache)
            print(f"  [{i+1}/{len(need_rpc)}] fetched")

    save_cache(cache)
    print("RPC done.")

    # ── Build output rows ──────────────────────────────────────────────────────
    rows = []
    for addr, kol, buy_blk in candidates:
        cache_key = f"{addr}_{buy_blk}"
        c = cache.get(cache_key, {})
        create_block = c.get("create_block", -1)
        entry_mcap   = c.get("entry_mcap", -1)

        if create_block <= 0 or entry_mcap <= 0:
            continue  # not found or non-standard

        delta = buy_blk - create_block
        if delta < 0 or delta > args.max_blocks:
            continue

        # Outcomes from final dataset
        fin        = final.get(addr, {})
        peak_mcap  = fin.get("peak_mcap_usd", 0)
        low_mcap   = fin.get("low_mcap_usd", 0)
        peak_x     = round(peak_mcap / entry_mcap, 1) if peak_mcap > 0 else ""
        low_x      = round(low_mcap  / entry_mcap, 2) if low_mcap  > 0 else ""

        # Other KOLs who also bought this token (from any KOL's trades)
        buyers     = all_buyers.get(addr, set())
        other_kols = sorted(buyers - {kol})
        multi_kol  = 1 if len(buyers) > 1 else 0

        rows.append({
            "kol":          kol,
            "token":        addr,
            "token_name":   token_names.get(addr, ""),
            "blocks_after": delta,
            "entry_mcap":   round(entry_mcap),
            "peak_mcap":    round(peak_mcap) if peak_mcap else "",
            "low_mcap":     round(low_mcap)  if low_mcap  else "",
            "peak_x":       peak_x,
            "low_x":        low_x,
            "2x":  1 if isinstance(peak_x, float) and peak_x >= 2  else 0,
            "3x":  1 if isinstance(peak_x, float) and peak_x >= 3  else 0,
            "5x":  1 if isinstance(peak_x, float) and peak_x >= 5  else 0,
            "10x": 1 if isinstance(peak_x, float) and peak_x >= 10 else 0,
            "20x": 1 if isinstance(peak_x, float) and peak_x >= 20 else 0,
            "also_bought_by": "|".join(other_kols),
            "multi_kol":    multi_kol,
        })

    rows.sort(key=lambda r: -(r["peak_x"] if isinstance(r["peak_x"], float) else 0))
    for i, r in enumerate(rows, 1):
        r["num"] = i

    # ── Write CSV ──────────────────────────────────────────────────────────────
    OUT.mkdir(parents=True, exist_ok=True)
    out_path = OUT / "sniper_all_cd.csv"
    fields = ["num","kol","token","token_name","blocks_after","entry_mcap",
              "peak_mcap","low_mcap","peak_x","low_x","2x","3x","5x","10x","20x",
              "multi_kol","also_bought_by"]
    with open(out_path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)

    n  = len(rows)
    lb = [r for r in rows if isinstance(r["peak_x"], float)]
    nl = len(lb)
    solo_rows  = [r for r in rows if r["multi_kol"] == 0]
    multi_rows = [r for r in rows if r["multi_kol"] == 1]

    print(f"\n=== {n} rows  ({nl} labeled) ===")
    print(f"  Solo (only C/D):        {len(solo_rows)}")
    print(f"  Multi-KOL (others too): {len(multi_rows)}")
    print(f"-> {out_path}\n")

    if nl:
        med = sorted(r["peak_x"] for r in lb)[nl // 2]
        print(f"Labeled stats (n={nl})  median={med:.1f}x")
        for t, k in [(2,"2x"),(3,"3x"),(5,"5x"),(10,"10x"),(20,"20x")]:
            cnt = sum(r[k] for r in lb)
            print(f"  {k}: {cnt}/{nl} = {cnt/nl:.0%}")

    print("\nPer-KOL:")
    for kol in target_kols:
        kr = [r for r in rows if r["kol"] == kol]
        kl = [r for r in kr if isinstance(r["peak_x"], float)]
        if kl:
            med = sorted(r["peak_x"] for r in kl)[len(kl) // 2]
            h5  = sum(r["5x"] for r in kl) / len(kl)
            h10 = sum(r["10x"] for r in kl) / len(kl)
            print(f"  {kol}: {len(kr)} total  labeled={len(kl)}  median={med:.1f}x  5x={h5:.0%}  10x={h10:.0%}")
        else:
            print(f"  {kol}: {len(kr)} total  no labels")

    # Solo breakdown
    solo_lb = [r for r in solo_rows if isinstance(r["peak_x"], float)]
    if solo_lb:
        med = sorted(r["peak_x"] for r in solo_lb)[len(solo_lb) // 2]
        h5  = sum(r["5x"] for r in solo_lb) / len(solo_lb)
        print(f"\nSolo-only labeled={len(solo_lb)}  median={med:.1f}x  5x={h5:.0%}")
    multi_lb = [r for r in multi_rows if isinstance(r["peak_x"], float)]
    if multi_lb:
        med = sorted(r["peak_x"] for r in multi_lb)[len(multi_lb) // 2]
        h5  = sum(r["5x"] for r in multi_lb) / len(multi_lb)
        print(f"Multi-KOL labeled={len(multi_lb)}  median={med:.1f}x  5x={h5:.0%}")


if __name__ == "__main__":
    main()
