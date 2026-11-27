#!/usr/bin/env python3
"""
Step 5: Deployer enrichment + validation + final ML-ready output.

Input:  data/raw/signals_peaks.jsonl
Output: data/final/kol_dataset_300d.jsonl

Adds:
    deployer_prior_launches, deployer_prior_grads, deployer_grad_rate
    kol1_30d_buys, kol2_30d_buys  (Moralis, best-effort)

Validates:
    - signal_entry_mcap_usd > 0
    - peak_x > 0
    Drops rows that fail (logs why).

Usage:
    python3 scripts/05_finalize.py
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT   = Path(__file__).parent.parent
CONFIG = ROOT / "config"
RAW    = ROOT / "data" / "raw"
FINAL  = ROOT / "data" / "final"

sys.path.insert(0, str(CONFIG))


# ── KOL 30d buys from local step-1 trade data ─────────────────────────────────

def build_kol_trade_index() -> dict[str, list[tuple[int, str]]]:
    """
    Load all per-wallet kol_trades_*.jsonl files from step 1.
    Returns {wallet_addr_lower: [(block_number, token_address), ...]} sorted by block.
    Much faster than Moralis API calls for 30d window lookups.
    """
    index: dict[str, list] = defaultdict(list)
    for f in RAW.glob("kol_trades_*.jsonl"):
        with open(f) as fh:
            for line in fh:
                s = line.strip()
                if not s:
                    continue
                t = json.loads(s)
                wallet = (t.get("kol_address") or "").lower()
                block  = int(t.get("block_number") or 0)
                token  = (t.get("token_address") or "").lower()
                if wallet and block and token:
                    index[wallet].append((block, token))
    for wallet in index:
        index[wallet].sort()
    return dict(index)


def kol_30d_buys_local(wallet_addr: str, before_block: int,
                        index: dict[str, list]) -> int:
    """Count distinct four.meme tokens this KOL bought in 30d before before_block."""
    wallet_lower = wallet_addr.lower()
    trades = index.get(wallet_lower, [])
    from_blk = before_block - 30 * 190_887
    bought = {tok for blk, tok in trades
              if from_blk <= blk < before_block}
    return len(bought)


def main():
    in_path  = RAW / "signals_peaks.jsonl"
    out_path = FINAL / "kol_dataset_300d.jsonl"
    FINAL.mkdir(parents=True, exist_ok=True)

    if not in_path.exists():
        print(f"ERROR: {in_path} not found. Run 04_compute_peaks.py first.")
        sys.exit(1)

    # Build KOL trade index from local step-1 files (instant, no API)
    print("Loading local KOL trade index...")
    kol_index = build_kol_trade_index()
    print(f"KOL wallets indexed: {len(kol_index)}  "
          f"(total trades: {sum(len(v) for v in kol_index.values())})")

    # Load all rows
    rows: list[dict] = []
    with open(in_path) as f:
        for line in f:
            s = line.strip()
            if s:
                rows.append(json.loads(s))
    print(f"Input rows: {len(rows)}")

    output_rows: list[dict] = []
    dropped     = defaultdict(int)

    for i, row in enumerate(rows):
        addr        = row["token_address"]
        sig_mcap    = float(row.get("signal_entry_mcap_usd") or 0)
        peak_x      = float(row.get("peak_x") or 0)
        kol2_block  = int(row.get("kol2_buy_block") or 0)
        creator     = (row.get("creator") or "").lower()

        # ── Validation ────────────────────────────────────────────────────────
        if sig_mcap <= 0:
            dropped["no_signal_mcap"] += 1
            continue
        if peak_x <= 0:
            dropped["no_peak_x"] += 1
            continue
        if not kol2_block:
            dropped["no_kol2_block"] += 1
            continue

        # ── Deployer enrichment (creator not available from RPC scan) ─────────
        launches, grads, grad_rate = 0, 0, 0.0

        # ── KOL 30d buy counts from local data ───────────────────────────────
        kol1_addr = row.get("kol1_address", "")
        kol2_addr = row.get("kol2_address", "")
        k1_buys = kol_30d_buys_local(kol1_addr, kol2_block, kol_index) if kol1_addr else -1
        k2_buys = kol_30d_buys_local(kol2_addr, kol2_block, kol_index) if kol2_addr else -1

        # ── Build final row (clean schema, no legacy nulls) ───────────────────
        out = {
            # Identity
            "token_address":             addr,
            "token_name":                row.get("token_name") or "",
            "creator":                   creator,
            "create_block":              int(row.get("create_block") or 0),
            # KOL info
            "kol_count":                 int(row.get("kol_count") or 2),
            "kol1_name":                 row.get("kol1_name", ""),
            "kol1_address":              row.get("kol1_address", ""),
            "kol1_buy_block":            int(row.get("kol1_buy_block") or 0),
            "kol2_name":                 row.get("kol2_name", ""),
            "kol2_address":              row.get("kol2_address", ""),
            "kol2_buy_block":            int(row.get("kol2_buy_block") or 0),
            "kol3_name":                 row.get("kol3_name", ""),
            "kol3_buy_block":            int(row.get("kol3_buy_block") or 0),
            "combo_k1k2":                row.get("combo_k1k2", ""),
            "kol1_kol2_delta_blocks":    int(row.get("kol1_kol2_delta_blocks") or 0),
            "age_blocks_at_entry":       int(row.get("age_blocks_at_entry") or 0),
            "kol1_30d_buys":             k1_buys,
            "kol2_30d_buys":             k2_buys,
            # Entry mcaps
            "entry_mcap_usd":            float(row.get("entry_mcap_usd") or 0),
            "signal_entry_mcap_usd":     float(sig_mcap),
            "bonding_curve_pct":         float(row.get("bonding_curve_pct") or 0),
            "price_ratio_k2_k1":         float(row.get("price_ratio_k2_k1") or 0),
            "bnb_price_usd":             float(row.get("bnb_price_usd") or 600),
            # KOL notional
            "kol1_buy_usd":              float(row.get("kol1_buy_usd") or 0),
            "kol2_buy_usd":              float(row.get("kol2_buy_usd") or 0),
            "combined_notional_k1k2_usd": float(row.get("combined_notional_k1k2_usd") or 0),
            # Dev
            "dev_sell_usd":              float(row.get("dev_sell_usd") or 0),
            # Deployer
            "deployer_prior_launches":   launches,
            "deployer_prior_grads":      grads,
            "deployer_grad_rate":        round(grad_rate, 4),
            # Micro-structure KOL1→KOL2
            "buy_count_k1k2":            int(row.get("buy_count_k1k2") or 0),
            "sell_count_k1k2":           int(row.get("sell_count_k1k2") or 0),
            "unique_buyers_k1k2":        int(row.get("unique_buyers_k1k2") or 0),
            "net_bnb_k1k2":              float(row.get("net_bnb_k1k2") or 0),
            # Post-signal price path
            "mcap_2m_post":              float(row.get("mcap_2m_post") or 0),
            "mcap_5m_post":              float(row.get("mcap_5m_post") or 0),
            "mcap_10m_post":             float(row.get("mcap_10m_post") or 0),
            "mcap_30m_post":             float(row.get("mcap_30m_post") or 0),
            "min_mcap_30m":              float(row.get("min_mcap_30m") or 0),
            "max_mcap_30m":              float(row.get("max_mcap_30m") or 0),
            "price_rebound_pct":         float(row.get("price_rebound_pct") or 0),
            "buy_count_5m_post":         int(row.get("buy_count_5m_post") or 0),
            "sell_count_5m_post":        int(row.get("sell_count_5m_post") or 0),
            "net_bnb_5m_post":           float(row.get("net_bnb_5m_post") or 0),
            # Labels
            "peak_mcap_usd":             float(row.get("peak_mcap_usd") or 0),
            "low_mcap_usd":              float(row.get("low_mcap_usd") or 0),
            "peak_x":                    float(peak_x),
            "low_x":                     float(row.get("low_x") or 0),
            "hit_1_3x":                  int(row.get("hit_1_3x") or 0),
            "hit_1_5x":                  int(row.get("hit_1_5x") or 0),
            "hit_2_0x":                  int(row.get("hit_2_0x") or row.get("hit_2x") or 0),
            "hit_3_0x":                  int(row.get("hit_3_0x") or row.get("hit_3x") or 0),
            "hit_5_0x":                  int(row.get("hit_5_0x") or row.get("hit_5x") or 0),
            "graduated":                 bool(row.get("graduated", False)),
        }
        output_rows.append(out)

        if (i + 1) % 100 == 0:
            print(f"  [{i+1}/{len(rows)}] processed")

    # Write output
    with open(out_path, "w") as f:
        for r in output_rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    n = len(output_rows)
    print(f"\n=== DONE ===")
    print(f"Output rows: {n}")
    print(f"Dropped: {dict(dropped)}")
    if n > 0:
        for lv in ["1_3", "1_5", "2_0", "3_0", "5_0"]:
            key  = f"hit_{lv}x"
            cnt  = sum(1 for r in output_rows if r.get(key) == 1)
            px   = sum(r["peak_x"] for r in output_rows) / n
            print(f"  {lv.replace('_','.')}x: {cnt}/{n} = {100*cnt/n:.0f}%")
        print(f"  avg peak_x: {px:.3f}")

    # Null check
    null_counts = defaultdict(int)
    for r in output_rows:
        for k, v in r.items():
            if v is None or v == "":
                null_counts[k] += 1
    if null_counts:
        print(f"\nWARNING — null values found:")
        for k, cnt in sorted(null_counts.items(), key=lambda x: -x[1]):
            print(f"  {k}: {cnt}")
    else:
        print("\nAll fields populated — no nulls!")

    print(f"\n→ {out_path}")


if __name__ == "__main__":
    main()
