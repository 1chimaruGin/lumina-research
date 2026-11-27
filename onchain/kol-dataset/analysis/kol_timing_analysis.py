#!/usr/bin/env python3
"""
kol_timing_analysis.py — Early vs late entry analysis for any KOL

Joins a KOL trades JSONL against cached peak/entry data, then compares
two groups: trades entered within --block-cutoff blocks of token creation
vs those entered later.

Usage:
  python3 kol_timing_analysis.py --trades <file.jsonl> [options]

Examples:
  # Default: D, <$9k mcap, ≤20 blocks = "early"
  python3 kol_timing_analysis.py --trades kol_dataset/data/raw/kol_trades_D.jsonl

  # Another KOL, different thresholds
  python3 kol_timing_analysis.py \\
      --trades kol_dataset/data/raw/kol_trades_E.jsonl \\
      --kol-address 0xABC... \\
      --mcap-max 15000 \\
      --block-cutoff 30

Data sources (in priority order):
  _post_entry_peaks_cache.json     — post-entry peak/low (run compute_post_entry_peaks.py first)
  _sniper_create_block_cache.json  — entry_mcap + create_block at KOL's buy block
  signals_peaks.jsonl              — fallback for entry_mcap + create_block
  _sniper_peaks_cache.json         — lifetime peak_mcap, low_mcap (valid for early entries)
  signals_peaks.jsonl              — fallback for peak data (lifetime, valid for early entries)

NOTE: For late entries (>N blocks after creation), lifetime peak data is misleading
because it includes price history before the KOL's entry. Run compute_post_entry_peaks.py
to build _post_entry_peaks_cache.json with accurate post-entry metrics.
"""
import argparse
import json
import sys
from pathlib import Path
from statistics import median, mean

ROOT = Path(__file__).parent.parent.parent
DATA_DIR = ROOT / "kol-dataset/data/raw"


# ─── loaders ─────────────────────────────────────────────────────────────────

def load_post_entry_peaks_cache(data_dir: Path) -> dict:
    """
    Key: "0xtoken_blocknumber"  (same key format as _sniper_create_block_cache)
    Value: {post_peak_x, post_low_x, hit_2x, hit_5x, hit_10x, ...}
    Built by compute_post_entry_peaks.py
    """
    p = data_dir / "_post_entry_peaks_cache.json"
    if not p.exists():
        return {}
    with open(p) as f:
        return json.load(f)


def load_create_block_cache(data_dir: Path) -> dict:
    """
    Key: "0xtoken_blocknumber"
    Value: {create_block, entry_mcap}
    """
    p = data_dir / "_sniper_create_block_cache.json"
    if not p.exists():
        return {}
    with open(p) as f:
        return json.load(f)


def load_peaks_cache(data_dir: Path) -> dict:
    """
    Key: token_address without 0x (lowercase)
    Value: {peak_mcap, low_mcap, peak_x, low_x, 2x, 3x, 5x, 10x, 20x, entry_mcap?}
    """
    p = data_dir / "_sniper_peaks_cache.json"
    if not p.exists():
        return {}
    with open(p) as f:
        raw = json.load(f)
    # Normalise keys: strip 0x prefix, lowercase
    return {k.lower().lstrip("0x").rjust(40, "0"): v for k, v in raw.items()}


def load_signals_peaks(data_dir: Path) -> dict:
    """
    Key: token_address lowercase
    Value: full signals_peaks record
    """
    p = data_dir / "signals_peaks.jsonl"
    if not p.exists():
        return {}
    out = {}
    with open(p) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
                out[d["token_address"].lower()] = d
            except Exception:
                pass
    return out


def load_trades(trades_file: Path, kol_address: str | None) -> list[dict]:
    trades = []
    with open(trades_file) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            d = json.loads(line)
            if kol_address and d.get("kol_address", "").lower() != kol_address.lower():
                continue
            trades.append(d)
    return trades


# ─── join logic ──────────────────────────────────────────────────────────────

def enrich_trade(trade: dict, cb_cache: dict, pk_cache: dict, sp: dict,
                 post_cache: dict) -> dict | None:
    """
    Returns enriched dict with:
      entry_mcap, create_block, blocks_after,
      peak_x, low_x, hit_30pct, hit_50pct, hit_70pct, hit_2x, hit_5x, hit_10x,
      peak_source  ("post_entry" | "lifetime")

    Peak/low priority:
      1. _post_entry_peaks_cache  — post-entry only, accurate for any timing
      2. _sniper_peaks_cache      — lifetime peak (accurate for early entries only)
      3. signals_peaks            — lifetime peak (accurate for early entries only)
    Returns None if we can't determine entry_mcap or any peak data.
    """
    token = trade["token_address"].lower()
    buy_block = int(trade["block_number"])

    # ── entry_mcap + create_block ──
    cb_key = f"{token}_{buy_block}"
    entry_mcap = None
    create_block = None

    if cb_key in cb_cache:
        entry_mcap = cb_cache[cb_key]["entry_mcap"]
        create_block = cb_cache[cb_key]["create_block"]
    elif token in sp:
        rec = sp[token]
        entry_mcap = rec.get("entry_mcap_usd")
        create_block = rec.get("create_block")

    if entry_mcap is None or entry_mcap <= 0:
        return None

    blocks_after = (buy_block - create_block) if create_block is not None else None

    # ── peak/low data ──
    peak_x = low_x = None
    peak_source = None

    # 1. Post-entry cache (accurate for any timing)
    if cb_key in post_cache:
        r = post_cache[cb_key]
        peak_x = r.get("post_peak_x")
        low_x  = r.get("post_low_x")
        peak_source = "post_entry"

    # 2. Lifetime caches (only reliable when blocks_after is small)
    if peak_x is None:
        pk_key = token[2:] if token.startswith("0x") else token
        if pk_key in pk_cache:
            r = pk_cache[pk_key]
            if r.get("peak_mcap") and entry_mcap:
                peak_x = r["peak_mcap"] / entry_mcap
                low_x  = r["low_mcap"] / entry_mcap if r.get("low_mcap") else None
                peak_source = "lifetime"
        elif token in sp:
            r = sp[token]
            if r.get("peak_mcap_usd") and entry_mcap:
                peak_x = r["peak_mcap_usd"] / entry_mcap
                low_x  = r["low_mcap_usd"] / entry_mcap if r.get("low_mcap_usd") else None
                peak_source = "lifetime"

    if peak_x is None:
        return None

    return {
        "token":        token,
        "token_name":   trade.get("token_name", ""),
        "buy_block":    buy_block,
        "create_block": create_block,
        "blocks_after": blocks_after,
        "entry_mcap":   entry_mcap,
        "peak_x":       peak_x,
        "low_x":        low_x,
        "peak_source":  peak_source,
        "hit_30pct": peak_x >= 1.30,
        "hit_50pct": peak_x >= 1.50,
        "hit_70pct": peak_x >= 1.70,
        "hit_2x":    peak_x >= 2.0,
        "hit_5x":    peak_x >= 5.0,
        "hit_10x":   peak_x >= 10.0,
    }


# ─── stats ───────────────────────────────────────────────────────────────────

def stats_block(rows: list[dict]) -> dict:
    if not rows:
        return {}
    n = len(rows)
    pxs = sorted(r["peak_x"] for r in rows)
    lxs = [r["low_x"] for r in rows if r["low_x"] is not None]

    return {
        "n": n,
        "hit_30": sum(1 for r in rows if r["hit_30pct"]),
        "hit_50": sum(1 for r in rows if r["hit_50pct"]),
        "hit_70": sum(1 for r in rows if r["hit_70pct"]),
        "hit_2x": sum(1 for r in rows if r["hit_2x"]),
        "hit_5x": sum(1 for r in rows if r["hit_5x"]),
        "hit_10x": sum(1 for r in rows if r["hit_10x"]),
        "med_peak": pxs[n // 2],
        "avg_peak": mean(pxs),
        "med_low":  sorted(lxs)[len(lxs) // 2] if lxs else None,
        "pct_below_50": sum(1 for x in lxs if x < 0.5) / len(lxs) if lxs else None,
        "med_blocks": median([r["blocks_after"] for r in rows if r["blocks_after"] is not None]) if rows else None,
        "med_entry_mcap": median([r["entry_mcap"] for r in rows]),
        "pct": lambda k: ...,  # placeholder, computed in print
    }


def pct(hits: int, n: int) -> str:
    return f"{hits/n:.1%}" if n else "—"


def xf(v) -> str:
    return f"{v:.2f}x" if v is not None else "—"


# ─── print report ────────────────────────────────────────────────────────────

def print_report(all_rows: list[dict], early: list[dict], late: list[dict],
                 mcap_max: float, block_cutoff: int, trades_file: str,
                 no_block_filter: list[dict]):
    def s(rows): return stats_block(rows)

    sa = s(all_rows)
    se = s(early)
    sl = s(late)

    W = 75

    print("=" * W)
    print(f"KOL TIMING ANALYSIS — {trades_file}")
    print(f"Filter: entry_mcap < ${mcap_max:,.0f}  |  Early = ≤{block_cutoff} blocks, Late = >{block_cutoff} blocks")
    print("=" * W)
    print()

    # Coverage
    total_no_filter = len(no_block_filter)
    print(f"Data coverage:")
    print(f"  Trades loaded:               {total_no_filter + len(all_rows) + (total_no_filter - total_no_filter):,}")

    # Recount
    print(f"  After mcap filter (<${mcap_max:,.0f}):  {len(all_rows):,}  (of which no blocks_after data: {sum(1 for r in all_rows if r['blocks_after'] is None):,})")
    print(f"  Early (≤{block_cutoff} blocks):           {len(early):,}")
    print(f"  Late (>{block_cutoff} blocks):            {len(late):,}")
    print()

    # Entry mcap distribution
    all_em = sorted(r["entry_mcap"] for r in all_rows)
    n = len(all_em)
    print(f"Entry mcap distribution (all <${mcap_max:,.0f}):")
    print(f"  min=${min(all_em):,.0f}  p25=${all_em[n//4]:,.0f}  med=${all_em[n//2]:,.0f}  p75=${all_em[3*n//4]:,.0f}  max=${max(all_em):,.0f}")
    print()

    # blocks_after distribution for early
    if early:
        ba_e = sorted(r["blocks_after"] for r in early if r["blocks_after"] is not None)
        if ba_e:
            ne = len(ba_e)
            print(f"blocks_after (early ≤{block_cutoff}):")
            print(f"  min={min(ba_e)}  p25={ba_e[ne//4]}  med={ba_e[ne//2]}  p75={ba_e[3*ne//4]}  max={max(ba_e)}")
            # histogram
            from collections import Counter
            hist = Counter()
            for b in ba_e:
                if b <= 5: hist["0-5"] += 1
                elif b <= 10: hist["6-10"] += 1
                elif b <= 15: hist["11-15"] += 1
                else: hist["16-20"] += 1
            print(f"  0-5: {hist['0-5']}  6-10: {hist['6-10']}  11-15: {hist['11-15']}  16-20: {hist['16-20']}")
    if late:
        ba_l = sorted(r["blocks_after"] for r in late if r["blocks_after"] is not None)
        if ba_l:
            nl = len(ba_l)
            print(f"blocks_after (late >{block_cutoff}):")
            print(f"  min={min(ba_l)}  p25={ba_l[nl//4]}  med={ba_l[nl//2]}  p75={ba_l[3*nl//4]}  max={max(ba_l)}")
    print()

    # ── Main comparison table ──
    print("=" * W)
    print("OUTCOME COMPARISON")
    print("=" * W)
    header = f"{'Group':<20} {'n':>5} {'30%+':>7} {'50%+':>7} {'70%+':>7} {'2x+':>7} {'5x+':>7} {'10x+':>7} {'Med Peak':>9}"
    print(header)
    print("-" * W)

    def row(label, rows):
        if not rows:
            print(f"  {label:<18} {'0':>5}")
            return
        st = s(rows)
        n = st["n"]
        print(f"  {label:<18} {n:>5} "
              f"{pct(st['hit_30'],n):>7} "
              f"{pct(st['hit_50'],n):>7} "
              f"{pct(st['hit_70'],n):>7} "
              f"{pct(st['hit_2x'],n):>7} "
              f"{pct(st['hit_5x'],n):>7} "
              f"{pct(st['hit_10x'],n):>7} "
              f"{xf(st['med_peak']):>9}")

    row("All <$9k", all_rows)
    row(f"Early (≤{block_cutoff} blk)", early)
    row(f"Late (>{block_cutoff} blk)", late)
    print()

    # ── Reliability ──
    print("=" * W)
    print("RELIABILITY — Downside Risk")
    print("=" * W)
    header2 = f"{'Group':<20} {'n':>5} {'Med Low':>8} {'<0.50x':>8} {'<0.35x':>8} {'<0.20x':>8} {'Avg Low':>8}"
    print(header2)
    print("-" * W)

    def row2(label, rows):
        if not rows:
            print(f"  {label:<18} {'0':>5}")
            return
        lxs = [r["low_x"] for r in rows if r["low_x"] is not None]
        n = len(rows)
        if not lxs:
            print(f"  {label:<18} {n:>5}  (no low data)")
            return
        nl = len(lxs)
        med_lx = sorted(lxs)[nl // 2]
        avg_lx = mean(lxs)
        b50 = sum(1 for x in lxs if x < 0.50)
        b35 = sum(1 for x in lxs if x < 0.35)
        b20 = sum(1 for x in lxs if x < 0.20)
        print(f"  {label:<18} {n:>5} "
              f"{xf(med_lx):>8} "
              f"{pct(b50,nl):>8} "
              f"{pct(b35,nl):>8} "
              f"{pct(b20,nl):>8} "
              f"{xf(avg_lx):>8}")

    row2("All <$9k", all_rows)
    row2(f"Early (≤{block_cutoff} blk)", early)
    row2(f"Late (>{block_cutoff} blk)", late)
    print()

    # ── P&L simulation ──
    print("=" * W)
    print("P&L SIMULATION (fixed $100/trade, sell at first 2x or hold to peak)")
    print("=" * W)

    def pnl(rows, label):
        if not rows:
            return
        total_in = len(rows) * 100
        total_out = 0
        wins2 = wins5 = losses = 0
        for r in rows:
            px = r["peak_x"]
            if px >= 2.0:
                total_out += 200
                wins2 += 1
                if px >= 5.0: wins5 += 1
            else:
                total_out += 100 * px
            if px < 1.0:
                losses += 1
        roi = (total_out - total_in) / total_in
        print(f"  {label}")
        print(f"    In: ${total_in:,.0f}  Out: ${total_out:,.0f}  ROI: {roi:+.1%}")
        print(f"    Wins(2x+): {wins2}  Wins(5x+): {wins5}  Losses(<1x): {losses}")
        print()

    pnl(all_rows, "All <$9k")
    pnl(early,    f"Early (≤{block_cutoff} blocks)")
    pnl(late,     f"Late (>{block_cutoff} blocks)")

    # ── Entry mcap sub-bands within each group ──
    print("=" * W)
    print("BREAKDOWN BY ENTRY MCAP BAND")
    print("=" * W)
    bands = [
        ("$0-$2k",   0,    2000),
        ("$2k-$4k",  2000, 4000),
        ("$4k-$6k",  4000, 6000),
        ("$6k-$9k",  6000, 9000),
    ]
    hdr = f"{'Band':<12} {'Group':<22} {'n':>5} {'30%+':>7} {'50%+':>7} {'70%+':>7} {'2x+':>7} {'5x+':>7} {'Med Peak':>9}"
    print(hdr)
    print("-" * W)
    for blabel, blo, bhi in bands:
        for glabel, grows in [(f"Early≤{block_cutoff}", early), (f"Late>{block_cutoff}", late)]:
            subset = [r for r in grows if blo <= r["entry_mcap"] < bhi]
            n = len(subset)
            if n == 0:
                print(f"  {blabel:<10} {glabel:<22} {'0':>5}")
                continue
            st = s(subset)
            print(f"  {blabel:<10} {glabel:<22} {n:>5} "
                  f"{pct(st['hit_30'],n):>7} "
                  f"{pct(st['hit_50'],n):>7} "
                  f"{pct(st['hit_70'],n):>7} "
                  f"{pct(st['hit_2x'],n):>7} "
                  f"{pct(st['hit_5x'],n):>7} "
                  f"{xf(st['med_peak']):>9}")
    print()

    # ── Block sub-bands within early group ──
    if early:
        print("=" * W)
        print(f"EARLY GROUP — BREAKDOWN BY blocks_after")
        print("=" * W)
        sub_bands = [(f"0-5", 0, 6), (f"6-10", 6, 11), (f"11-15", 11, 16), (f"16-{block_cutoff}", 16, block_cutoff+1)]
        hdr3 = f"{'Blocks':<12} {'n':>5} {'30%+':>7} {'50%+':>7} {'70%+':>7} {'2x+':>7} {'5x+':>7} {'Med Peak':>9} {'Med Entry':>10}"
        print(hdr3)
        print("-" * W)
        for blabel, blo, bhi in sub_bands:
            subset = [r for r in early if r["blocks_after"] is not None and blo <= r["blocks_after"] < bhi]
            n = len(subset)
            if n == 0:
                print(f"  {blabel:<10} {'0':>5}")
                continue
            st = s(subset)
            print(f"  {blabel:<10} {n:>5} "
                  f"{pct(st['hit_30'],n):>7} "
                  f"{pct(st['hit_50'],n):>7} "
                  f"{pct(st['hit_70'],n):>7} "
                  f"{pct(st['hit_2x'],n):>7} "
                  f"{pct(st['hit_5x'],n):>7} "
                  f"{xf(st['med_peak']):>9} "
                  f"${st['med_entry_mcap']:>8,.0f}")
        print()

    # ── Late group block distribution ──
    if late:
        ba_late = [r["blocks_after"] for r in late if r["blocks_after"] is not None]
        if ba_late:
            print("=" * W)
            print(f"LATE GROUP — BREAKDOWN BY blocks_after")
            print("=" * W)
            # Dynamic bands
            ba_sorted = sorted(ba_late)
            n_late = len(ba_sorted)
            p25 = ba_sorted[n_late // 4]
            p50 = ba_sorted[n_late // 2]
            p75 = ba_sorted[3 * n_late // 4]
            late_bands = [
                (f"{block_cutoff+1}-{p25}", block_cutoff+1, p25+1),
                (f"{p25+1}-{p50}", p25+1, p50+1),
                (f"{p50+1}-{p75}", p50+1, p75+1),
                (f"{p75+1}+", p75+1, 99999),
            ]
            hdr4 = f"{'Blocks':<14} {'n':>5} {'30%+':>7} {'50%+':>7} {'70%+':>7} {'2x+':>7} {'5x+':>7} {'Med Peak':>9} {'Med Entry':>10}"
            print(hdr4)
            print("-" * W)
            for blabel, blo, bhi in late_bands:
                subset = [r for r in late if r["blocks_after"] is not None and blo <= r["blocks_after"] < bhi]
                n = len(subset)
                if n == 0:
                    print(f"  {blabel:<12} {'0':>5}")
                    continue
                st = s(subset)
                print(f"  {blabel:<12} {n:>5} "
                      f"{pct(st['hit_30'],n):>7} "
                      f"{pct(st['hit_50'],n):>7} "
                      f"{pct(st['hit_70'],n):>7} "
                      f"{pct(st['hit_2x'],n):>7} "
                      f"{pct(st['hit_5x'],n):>7} "
                      f"{xf(st['med_peak']):>9} "
                      f"${st['med_entry_mcap']:>8,.0f}")
            print()

    # Data source breakdown
    src_counts: dict[str, int] = {}
    for r in all_rows:
        s = r.get("peak_source", "unknown")
        src_counts[s] = src_counts.get(s, 0) + 1
    print("Peak data sources used:")
    for src, cnt in sorted(src_counts.items()):
        note = " ← accurate for any entry timing" if src == "post_entry" else " ← lifetime peak, INACCURATE for late entries"
        print(f"  {src}: {cnt}{note}")
    print()
    print("NOTE: Run compute_post_entry_peaks.py to replace 'lifetime' with accurate post-entry data.")
    print("      entry_mcap from _sniper_create_block_cache (KOL's actual buy block) where available.")


# ─── main ─────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--trades",       required=True,  help="JSONL file of KOL trades")
    parser.add_argument("--kol-address",  default=None,   help="Filter by KOL wallet address")
    parser.add_argument("--mcap-max",     type=float, default=9000, help="Max entry mcap (default 9000)")
    parser.add_argument("--block-cutoff", type=int,   default=20,   help="Early vs late boundary (default 20)")
    parser.add_argument("--data-dir",     default=str(DATA_DIR),    help="Directory with cache files")
    args = parser.parse_args()

    data_dir = Path(args.data_dir)
    trades_file = Path(args.trades)
    if not trades_file.is_absolute():
        trades_file = ROOT / trades_file

    print(f"Loading caches from {data_dir} ...", file=sys.stderr)
    post_cache = load_post_entry_peaks_cache(data_dir)
    cb_cache   = load_create_block_cache(data_dir)
    pk_cache   = load_peaks_cache(data_dir)
    sp         = load_signals_peaks(data_dir)
    print(
        f"  post_entry_peaks: {len(post_cache):,}  "
        f"create_block_cache: {len(cb_cache):,}  "
        f"peaks_cache: {len(pk_cache):,}  "
        f"signals_peaks: {len(sp):,}",
        file=sys.stderr,
    )
    if len(post_cache) == 0:
        print(
            "  WARNING: _post_entry_peaks_cache.json is empty.\n"
            "  Late entries (>N blocks) will use lifetime peak data which is inaccurate.\n"
            "  Run: python3 kol-dataset/analysis/compute_post_entry_peaks.py --trades <file> --min-blocks-after 21",
            file=sys.stderr,
        )

    print(f"Loading trades from {trades_file} ...", file=sys.stderr)
    raw_trades = load_trades(trades_file, args.kol_address)
    print(f"  Raw trades: {len(raw_trades):,}", file=sys.stderr)

    # Enrich
    enriched = []
    skipped_no_data = 0
    for t in raw_trades:
        r = enrich_trade(t, cb_cache, pk_cache, sp, post_cache)
        if r is None:
            skipped_no_data += 1
        else:
            enriched.append(r)
    print(f"  Enriched: {len(enriched):,}  skipped (no data): {skipped_no_data:,}", file=sys.stderr)

    # Filter by mcap
    all_rows = [r for r in enriched if r["entry_mcap"] < args.mcap_max]
    print(f"  After mcap filter (<${args.mcap_max:,.0f}): {len(all_rows):,}", file=sys.stderr)

    # Split by blocks_after
    early = [r for r in all_rows if r["blocks_after"] is not None and r["blocks_after"] <= args.block_cutoff]
    late  = [r for r in all_rows if r["blocks_after"] is not None and r["blocks_after"] >  args.block_cutoff]
    # no_blocks = [r for r in all_rows if r["blocks_after"] is None]

    print(file=sys.stderr)

    print_report(
        all_rows=all_rows,
        early=early,
        late=late,
        mcap_max=args.mcap_max,
        block_cutoff=args.block_cutoff,
        trades_file=trades_file.name,
        no_block_filter=[],
    )


if __name__ == "__main__":
    main()
