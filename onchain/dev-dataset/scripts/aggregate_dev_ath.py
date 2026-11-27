#!/usr/bin/env python3
"""
aggregate_dev_ath.py — Summarise per-dev ATH stats from enriched CSV.

Reads the output of enrich_dev_tokens_ath.py and prints a ranked table of devs
sorted by their best ATH token.  Optionally writes a summary CSV via --out.

Usage:
  python3 scripts/aggregate_dev_ath.py
  python3 scripts/aggregate_dev_ath.py --in ../dev_tokens_enriched.csv
  python3 scripts/aggregate_dev_ath.py --min-tokens 2 --out ../dev_ath_summary.csv
  python3 scripts/aggregate_dev_ath.py --sort avg_ath
"""
from __future__ import annotations

import argparse
import csv
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT   = SCRIPT_DIR.parent.parent
DATA_ROOT   = SCRIPT_DIR.parent          # dev-dataset/

SORT_KEYS = {"max_ath", "avg_ath", "total", "graduated", "over_10k", "over_50k", "over_100k"}


def parse_float(s: str) -> float | None:
    s = (s or "").strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def fmt(n: float) -> str:
    if n >= 1_000_000:
        return f"${n/1_000_000:.2f}M"
    if n >= 1_000:
        return f"${n/1_000:.1f}k"
    return f"${n:.0f}"


def main() -> None:
    ap = argparse.ArgumentParser(description="Aggregate per-dev ATH stats")
    ap.add_argument("--in", dest="in_path", type=Path,
                    default=DATA_ROOT / "dev_tokens_enriched.csv",
                    help="Enriched CSV from enrich_dev_tokens_ath.py")
    ap.add_argument("--out", dest="out_path", type=Path, default=None,
                    help="Write summary CSV to this path")
    ap.add_argument("--min-tokens", type=int, default=1,
                    help="Minimum token count to include a dev (default: 1)")
    ap.add_argument("--min-ath", type=float, default=0.0,
                    help="Minimum max ATH USD to include a dev (default: 0)")
    ap.add_argument("--sort", choices=sorted(SORT_KEYS), default="max_ath",
                    help="Sort column (default: max_ath)")
    ap.add_argument("--top", type=int, default=0,
                    help="Show only top N devs (default: 0 = all)")
    args = ap.parse_args()

    if not args.in_path.exists():
        sys.exit(f"Input file not found: {args.in_path}")

    # ── Collect per-dev stats ──────────────────────────────────────────────────
    devs: dict[str, dict[str, Any]] = defaultdict(lambda: {
        "total": 0,
        "graduated": 0,
        "with_ath": 0,
        "ath_values": [],
        "sources": defaultdict(int),   # gecko / gecko_fdv_current / dex_current / none
        "tokens": [],                  # (ath, token_addr, token_name) for best-token lookup
    })

    with open(args.in_path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            dev = (row.get("dev_address") or "").strip().lower()
            if not dev:
                continue
            st = devs[dev]
            st["total"] += 1

            graduated = (row.get("graduated") or "").strip().lower() in ("1", "true", "yes")
            if graduated:
                st["graduated"] += 1

            source = (row.get("ath_source") or "none").strip()
            st["sources"][source] += 1

            ath = parse_float(row.get("ath_mcap_usd") or "")
            token_addr = (row.get("token_address") or "").strip().lower()
            token_name = (row.get("token_name") or "").strip()

            if ath is not None and ath > 0:
                st["with_ath"] += 1
                st["ath_values"].append(ath)
                st["tokens"].append((ath, token_addr, token_name))

    # ── Compute summary rows ───────────────────────────────────────────────────
    rows: list[dict] = []
    for dev, st in devs.items():
        vals = st["ath_values"]
        total = st["total"]
        if total < args.min_tokens:
            continue
        max_ath = max(vals) if vals else 0.0
        if max_ath < args.min_ath:
            continue

        avg_ath = sum(vals) / len(vals) if vals else 0.0
        best_token = max(st["tokens"], key=lambda x: x[0]) if st["tokens"] else (0.0, "", "")
        sources = dict(st["sources"])

        rows.append({
            "dev_address": dev,
            "total": total,
            "graduated": st["graduated"],
            "with_ath": st["with_ath"],
            "max_ath": max_ath,
            "avg_ath": avg_ath,
            "over_10k": sum(1 for v in vals if v >= 10_000),
            "over_50k": sum(1 for v in vals if v >= 50_000),
            "over_100k": sum(1 for v in vals if v >= 100_000),
            "over_1m": sum(1 for v in vals if v >= 1_000_000),
            "best_token_addr": best_token[1],
            "best_token_name": best_token[2],
            "source_gecko": sources.get("gecko", 0),
            "source_gecko_fdv": sources.get("gecko_fdv_current", 0),
            "source_dex": sources.get("dex_current", 0),
            "source_none": sources.get("none", 0),
        })

    rows.sort(key=lambda r: r[args.sort], reverse=True)
    if args.top:
        rows = rows[:args.top]

    if not rows:
        print("No devs matched filters.")
        return

    # ── Print table ───────────────────────────────────────────────────────────
    hdr = (f"{'DEV':<44}  {'TOK':>4}  {'GRAD':>4}  {'ATH':>4}  "
           f"{'MAX ATH':>10}  {'AVG ATH':>10}  {'≥10k':>5}  {'≥50k':>5}  "
           f"{'≥100k':>5}  {'≥1M':>4}  BEST TOKEN")
    print(hdr)
    print("-" * len(hdr))

    for r in rows:
        best = f"{r['best_token_name'][:18]} ({r['best_token_addr'][:10]}...)" if r["best_token_addr"] else ""
        print(
            f"{r['dev_address']:<44}  "
            f"{r['total']:>4}  "
            f"{r['graduated']:>4}  "
            f"{r['with_ath']:>4}  "
            f"{fmt(r['max_ath']) if r['max_ath'] else '—':>10}  "
            f"{fmt(r['avg_ath']) if r['avg_ath'] else '—':>10}  "
            f"{r['over_10k']:>5}  "
            f"{r['over_50k']:>5}  "
            f"{r['over_100k']:>5}  "
            f"{r['over_1m']:>4}  "
            f"{best}"
        )

    print()
    print(f"Total devs: {len(rows)}  |  Source breakdown across all rows shown above:")
    total_gecko = sum(r["source_gecko"] for r in rows)
    total_fdv   = sum(r["source_gecko_fdv"] for r in rows)
    total_dex   = sum(r["source_dex"] for r in rows)
    total_none  = sum(r["source_none"] for r in rows)
    total_all   = total_gecko + total_fdv + total_dex + total_none
    print(f"  gecko OHLCV (accurate ATH): {total_gecko:>6}  ({100*total_gecko/total_all:.1f}%)")
    print(f"  gecko FDV current:          {total_fdv:>6}  ({100*total_fdv/total_all:.1f}%)")
    print(f"  dexscreener current:        {total_dex:>6}  ({100*total_dex/total_all:.1f}%)")
    print(f"  no data:                    {total_none:>6}  ({100*total_none/total_all:.1f}%)")

    # ── Optional CSV output ────────────────────────────────────────────────────
    if args.out_path:
        fieldnames = [
            "dev_address", "total", "graduated", "with_ath",
            "max_ath", "avg_ath", "over_10k", "over_50k", "over_100k", "over_1m",
            "best_token_addr", "best_token_name",
            "source_gecko", "source_gecko_fdv", "source_dex", "source_none",
        ]
        with open(args.out_path, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)
        print(f"\nSummary CSV written to: {args.out_path}")


if __name__ == "__main__":
    main()
