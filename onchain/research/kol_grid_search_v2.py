"""
kol_grid_search_v2.py — extended TP/SL grid, restricted to 6 positive-EV KOLs.

KOLs: J, G, D, M, K, H (from v1 grid: these were the only $/trade > $0.50)

Extended grid:
  TP ∈ {10, 15, 20, 25, 30, 35, 40, 50, 60, 75, 100, 150, 200}%
  SL ∈ {3, 5, 7, 10, 12, 15, 20, 25, 30}%
  → 13 × 9 = 117 combos

Setup unchanged:
  - Copy at +1 block, position 0.03 BNB
  - 1% fee/side + size-aware slip + 1 gwei gas
  - Skip first 10 blocks, max hold 200 blocks
  - KOL buy ≥ $400 (drops spam-after-big)

Mcap buckets: <5k, 5-10k, 10-20k, 20-50k, 50k+
"""
import csv, sys, time
from pathlib import Path
from collections import defaultdict
from datetime import timezone, timedelta, datetime

sys.path.insert(0, "/home/kyi/LuminaV2/onchain/launchpad-snipe/tools")
from db import get_client

BNB_USD       = 640.0
SIZE_BNB      = 0.03
FEE_PER_SIDE  = 0.01
GAS_BNB       = 0.00056
TOTAL_SUPPLY  = 1_000_000_000
MIN_KOL_USD   = 400.0
MIN_KOL_BNB   = MIN_KOL_USD / BNB_USD
MAX_HOLD_BLK  = 200
SKIP_BLOCKS   = 10

TP_GRID = [0.10, 0.15, 0.20, 0.25, 0.30, 0.35, 0.40, 0.50,
           0.60, 0.75, 1.00, 1.50, 2.00]
SL_GRID = [0.03, 0.05, 0.07, 0.10, 0.12, 0.15, 0.20, 0.25, 0.30]

MCAP_BUCKETS = [
    ("<5k",      0,        5000),
    ("5k-10k",   5000,     10000),
    ("10k-20k",  10000,    20000),
    ("20k-50k",  20000,    50000),
    ("50k+",     50000,    1e15),
]

# Only the 6 positive-EV KOLs from v1 grid
KOL_WALLETS = {
    "0x2ce9d43d1cba6ae31d7f07bfe0098dfa2d833373": "D",
    "0x7e8fb0392542812476d9f2d0d71c01d1fa0776c5": "G",
    "0xa7d4ffc4eca3c71af150ce302560a9d04a1d2b9f": "H",
    "0x8d5624fa29526c879a1ca7560961e4c5a08089ae": "J",
    "0xa05ec35f7d1eba823cff2ed26aeaed419683742f": "K",
    "0xc2c6acd377458010713e733e1b21dd6f670d091c": "M",
}
KOL_SET = set(KOL_WALLETS.keys())

OUT_MD  = Path("/home/kyi/LuminaV2/onchain/research/2026-05-12_kol_grid_v2.md")
OUT_CSV = Path("/home/kyi/LuminaV2/onchain/research/2026-05-12_kol_grid_v2_best.csv")


def mcap(qi_wei, to_wei):
    if not to_wei or to_wei == 0: return 0
    return (float(qi_wei) / float(to_wei)) * TOTAL_SUPPLY * BNB_USD


def slip(size_bnb, mcap_usd):
    if mcap_usd <= 0: return 0.5
    return min(0.5, size_bnb / (mcap_usd / BNB_USD))


def pnl_copy(em, ex):
    if em <= 0 or ex <= 0: return 0.0
    si, so = slip(SIZE_BNB, em), slip(SIZE_BNB, ex)
    g = ex / em
    net = g * (1 - FEE_PER_SIDE - si) * (1 - FEE_PER_SIDE - so)
    return (SIZE_BNB * net - SIZE_BNB - GAS_BNB) * BNB_USD


def simulate(events, em, tp, sl):
    if em <= 0: return (0.0, "bad_entry")
    sl_thresh = em * (1 - sl)
    tp_thresh = em * (1 + tp)
    last = em
    for offset, qi, to in events:
        m = mcap(qi, to)
        if m <= 0: continue
        if m > em * 50 and qi < 1e15: continue
        last = m
        if offset > MAX_HOLD_BLK:
            return (pnl_copy(em, m), "timeout")
        if offset < SKIP_BLOCKS:
            continue
        if m <= sl_thresh:
            return (pnl_copy(em, m), "sl")
        if m >= tp_thresh:
            return (pnl_copy(em, tp_thresh), "tp")
    return (pnl_copy(em, last), "end")


def bucket_of(em):
    for name, lo, hi in MCAP_BUCKETS:
        if lo <= em < hi:
            return name
    return "?"


def main():
    c = get_client()
    c.command("SET max_memory_usage=15000000000")

    print(f"Loading buys for 6 KOLs ({','.join(KOL_WALLETS.values())}), ≥ ${MIN_KOL_USD}…")
    t0 = time.time()
    kol_list_sql = "','".join(KOL_SET)
    kol_buys = c.query(f"""
        SELECT b.token_addr, b.buyer, b.block,
               toFloat64(b.quote_in)/1e18 AS qi_bnb,
               toFloat64(b.tokens_out) AS to_amt,
               t.create_ts
        FROM token_buyers b
        LEFT JOIN tokens t ON t.token_addr = b.token_addr
        WHERE b.buyer IN ('{kol_list_sql}')
          AND b.is_buy = 1
          AND toFloat64(b.quote_in)/1e18 >= {MIN_KOL_BNB}
        ORDER BY b.token_addr, b.block, b.log_index
    """).result_rows
    print(f"  {len(kol_buys):,} KOL buys ({time.time()-t0:.1f}s)")

    tokens_needed = sorted({r[0] for r in kol_buys})
    print(f"  {len(tokens_needed):,} unique tokens; pulling events…")
    t1 = time.time()
    BATCH = 1500
    events_by_token = defaultdict(list)
    for i in range(0, len(tokens_needed), BATCH):
        batch = tokens_needed[i:i+BATCH]
        toks = "','".join(batch)
        ev_rows = c.query(f"""
            SELECT token_addr, block, log_index,
                   toFloat64(quote_in) AS qi_wei,
                   toFloat64(tokens_out) AS to_amt
            FROM token_buyers
            WHERE token_addr IN ('{toks}')
            ORDER BY token_addr, block, log_index
        """).result_rows
        for er in ev_rows:
            events_by_token[er[0]].append(er)
    print(f"  events loaded ({time.time()-t1:.1f}s)")

    # Pre-compute per-trade
    print("Pre-computing entry data…")
    trades = []
    dates = []
    for tok, buyer, blk, qi_bnb, to_amt, ts in kol_buys:
        kol_name = KOL_WALLETS.get((buyer or "").lower(), "?")
        evs = events_by_token.get(tok, [])
        plus1 = None
        our_entry_block = None
        events_after = []
        for er in evs:
            _, e_blk, _, e_qi, e_to = er
            if e_blk <= blk:
                continue
            if plus1 is None:
                plus1 = (e_blk, e_qi, e_to)
                our_entry_block = e_blk
                continue
            offset = e_blk - our_entry_block
            if offset > MAX_HOLD_BLK + 5:
                break
            events_after.append((offset, e_qi, e_to))
        if plus1 is None: continue
        em = mcap(plus1[1], plus1[2])
        if em <= 0: continue
        trades.append((kol_name, em, events_after))
        # Filter epoch-zero / pre-2024 NULL artifacts
        if ts and ts.year >= 2024:
            dates.append(ts)
    print(f"  {len(trades):,} simulatable trades")

    # Date span — always use block-derived because `tokens.create_ts` is only
    # populated for the recent ~30 days even though token_buyers events extend
    # back much further. Block span is the true trading window.
    blocks_used = [b for (_t, _bu, b, _q, _to, _ts) in kol_buys]
    if blocks_used:
        block_span = max(blocks_used) - min(blocks_used)
        span_days = max(1, int(block_span * 0.45 / 86400))
        print(f"  block range: {min(blocks_used):,} → {max(blocks_used):,} "
              f"({block_span:,} blocks ≈ {span_days} days)")
    else:
        span_days = 1
    d_min = "block-derived"
    d_max = f"{span_days}d"

    # Grid simulate
    n_cells = len(TP_GRID) * len(SL_GRID)
    print(f"Simulating {n_cells} grid cells × {len(trades):,} trades = "
          f"{n_cells*len(trades):,} simulations…")
    t2 = time.time()
    by_cell = defaultdict(lambda: {"n": 0, "pnl": 0.0, "wins": 0})

    for kn, em, events_after in trades:
        bkt = bucket_of(em)
        is_sweet = bkt in ("10k-20k", "20k-50k")  # 10k-50k sweet spot
        for tp in TP_GRID:
            for sl in SL_GRID:
                pnl, _ = simulate(events_after, em, tp, sl)
                for key in [(kn, bkt, tp, sl),
                            ("ALL6", bkt, tp, sl),
                            (kn, "ALL", tp, sl),
                            ("ALL6", "ALL", tp, sl)]:
                    c_ = by_cell[key]
                    c_["n"] += 1; c_["pnl"] += pnl
                    if pnl > 0: c_["wins"] += 1
                if is_sweet:
                    for key in [(kn, "SWEET", tp, sl),
                                ("ALL6", "SWEET", tp, sl)]:
                        c_ = by_cell[key]
                        c_["n"] += 1; c_["pnl"] += pnl
                        if pnl > 0: c_["wins"] += 1
    print(f"  grid done ({time.time()-t2:.1f}s)")

    # Best cell per (kol, bucket)
    best = {}
    seen_keys = sorted({(k, b) for (k, b, _t, _s) in by_cell.keys()})
    for kol, bkt in seen_keys:
        cands = [((tp, sl), by_cell[(kol, bkt, tp, sl)])
                 for tp in TP_GRID for sl in SL_GRID
                 if (kol, bkt, tp, sl) in by_cell and by_cell[(kol, bkt, tp, sl)]["n"] > 0]
        if not cands: continue
        bts, bcell = max(cands, key=lambda x: x[1]["pnl"])
        best[(kol, bkt)] = (bts[0], bts[1], bcell["pnl"],
                            bcell["pnl"]/max(1,bcell["n"]),
                            100*bcell["wins"]/max(1,bcell["n"]),
                            bcell["n"])

    # ─── Render ──────────────────────────────────────────────────────
    md = ["# KOL grid search v2 — D/G/J/M/K/H, extended TP/SL (2026-05-12)\n"]
    md.append(f"Setup:")
    md.append(f"- KOLs: D, G, J, M, K, H (positive-EV in v1 grid)")
    md.append(f"- Filter: KOL buy ≥ ${MIN_KOL_USD}")
    md.append(f"- Copy at +1 block, position {SIZE_BNB} BNB, "
              f"1% fee/side + slip + 1 gwei gas (${GAS_BNB*BNB_USD:.2f}/RT)")
    md.append(f"- Skip first {SKIP_BLOCKS} blocks, max hold {MAX_HOLD_BLK} blocks")
    md.append(f"- TP grid (%): {[int(t*100) for t in TP_GRID]}")
    md.append(f"- SL grid (%): {[int(s*100) for s in SL_GRID]}")
    md.append(f"- Sample: **{len(trades):,} copyable buys** over **{span_days} days** "
              f"({d_min} → {d_max})\n")

    # 1. Combined 6-KOL × SWEET spot grid (this is the headline)
    md.append("## 1. ALL 6 KOLs × [10k-50k] mcap sweet spot — $/trade matrix\n")
    md.append("Rows = SL, Cols = TP. **Bold = positive**.\n")
    md.append("|       | " + " | ".join(f"TP {int(tp*100):>3}%" for tp in TP_GRID) + " |")
    md.append("|" + "---|" * (len(TP_GRID)+1))
    for sl in SL_GRID:
        row = [f"SL {int(sl*100):>2}%"]
        for tp in TP_GRID:
            cell = by_cell.get(("ALL6", "SWEET", tp, sl))
            if cell and cell["n"]:
                pt = cell["pnl"] / cell["n"]
                row.append(f"**${pt:+.2f}**" if pt > 0 else f"${pt:+.2f}")
            else:
                row.append("—")
        md.append("| " + " | ".join(row) + " |")

    b = best.get(("ALL6", "SWEET"))
    if b:
        tp, sl, tot, pt, wr, n = b
        per_day = tot / span_days
        md.append(f"\n**Best sweet-spot:** TP+{int(tp*100)}% SL−{int(sl*100)}% → "
                  f"**${pt:+.2f}/trade** × {n:,} trades = **${tot:+,.0f} total** "
                  f"({wr:.1f}% win)")
        md.append(f"Over {span_days} days → **${per_day:+.2f}/day backtest** "
                  f"(at {SIZE_BNB} BNB position)")
    md.append("")

    # 2. ALL 6 × ALL mcap
    md.append("## 2. ALL 6 KOLs × ALL mcap — $/trade matrix\n")
    md.append("|       | " + " | ".join(f"TP {int(tp*100):>3}%" for tp in TP_GRID) + " |")
    md.append("|" + "---|" * (len(TP_GRID)+1))
    for sl in SL_GRID:
        row = [f"SL {int(sl*100):>2}%"]
        for tp in TP_GRID:
            cell = by_cell.get(("ALL6", "ALL", tp, sl))
            if cell and cell["n"]:
                pt = cell["pnl"] / cell["n"]
                row.append(f"**${pt:+.2f}**" if pt > 0 else f"${pt:+.2f}")
            else:
                row.append("—")
        md.append("| " + " | ".join(row) + " |")
    b = best.get(("ALL6", "ALL"))
    if b:
        tp, sl, tot, pt, wr, n = b
        per_day = tot / span_days
        md.append(f"\n**Best:** TP+{int(tp*100)}% SL−{int(sl*100)}% → "
                  f"**${pt:+.2f}/trade** × {n:,} = **${tot:+,.0f}** ({wr:.1f}% win, "
                  f"${per_day:+.2f}/day backtest)")
    md.append("")

    # 3. Per-mcap-bucket best (ALL6)
    md.append("## 3. Best (TP, SL) per mcap bucket — ALL 6 KOLs combined\n")
    md.append("| Bucket | Trades | Best TP | Best SL | $/trade | Win % | Total | $/day |")
    md.append("|---|---|---|---|---|---|---|---|")
    for bname, _, _ in MCAP_BUCKETS:
        b = best.get(("ALL6", bname))
        if not b: continue
        tp, sl, tot, pt, wr, n = b
        per_day = tot / span_days
        emo = "**" if pt > 0 else ""
        md.append(f"| {bname} | {n:,} | +{int(tp*100)}% | −{int(sl*100)}% | "
                  f"{emo}${pt:+.2f}{emo} | {wr:.1f}% | ${tot:+,.0f} | "
                  f"{emo}${per_day:+.2f}{emo} |")
    md.append("")

    # 4. Per-KOL best across all buckets (using full sample)
    md.append("## 4. Per-KOL: best single-config across ALL mcap\n")
    md.append("| KOL | Trades | Best TP | Best SL | $/trade | Win % | Total | $/day |")
    md.append("|---|---|---|---|---|---|---|---|")
    per_kol_rows = []
    for kn in sorted(KOL_WALLETS.values()) + ["ALL6"]:
        b = best.get((kn, "ALL"))
        if b: per_kol_rows.append((kn, *b))
    per_kol_rows.sort(key=lambda x: -x[4])  # by $/trade
    for kn, tp, sl, tot, pt, wr, n in per_kol_rows:
        per_day = tot / span_days
        emo = "**" if pt > 0 else ""
        md.append(f"| {emo}{kn}{emo} | {n:,} | +{int(tp*100)}% | −{int(sl*100)}% | "
                  f"{emo}${pt:+.2f}{emo} | {wr:.1f}% | ${tot:+,.0f} | "
                  f"{emo}${per_day:+.2f}{emo} |")
    md.append("")

    # 5. Per-KOL best in SWEET spot
    md.append("## 5. Per-KOL: best single-config in [10k-50k] sweet spot\n")
    md.append("| KOL | Trades | Best TP | Best SL | $/trade | Win % | Total | $/day |")
    md.append("|---|---|---|---|---|---|---|---|")
    rows = []
    for kn in sorted(KOL_WALLETS.values()) + ["ALL6"]:
        b = best.get((kn, "SWEET"))
        if b: rows.append((kn, *b))
    rows.sort(key=lambda x: -x[4])
    for kn, tp, sl, tot, pt, wr, n in rows:
        per_day = tot / span_days
        emo = "**" if pt > 0 else ""
        md.append(f"| {emo}{kn}{emo} | {n:,} | +{int(tp*100)}% | −{int(sl*100)}% | "
                  f"{emo}${pt:+.2f}{emo} | {wr:.1f}% | ${tot:+,.0f} | "
                  f"{emo}${per_day:+.2f}{emo} |")
    md.append("")

    # 6. Top-20 individual cells (KOL × bucket × TP × SL)
    md.append("## 6. Top 20 individual cells (KOL × bucket × TP × SL)\n")
    md.append("Filter: ≥ 50 trades to avoid small-sample winners.\n")
    md.append("| Rank | KOL | Mcap | TP | SL | Trades | $/trade | Win % | Total | $/day |")
    md.append("|---|---|---|---|---|---|---|---|---|---|")
    all_cells = []
    for (kol, bkt, tp, sl), cell in by_cell.items():
        if kol == "ALL6" or bkt in ("ALL", "SWEET"): continue
        if cell["n"] < 50: continue
        all_cells.append((kol, bkt, tp, sl, cell))
    all_cells.sort(key=lambda x: -x[4]["pnl"]/max(1, x[4]["n"]))
    for i, (kol, bkt, tp, sl, cell) in enumerate(all_cells[:20], 1):
        pt = cell["pnl"] / cell["n"]
        wr = 100*cell["wins"]/cell["n"]
        md.append(f"| {i} | {kol} | {bkt} | +{int(tp*100)}% | −{int(sl*100)}% | "
                  f"{cell['n']:,} | **${pt:+.2f}** | {wr:.1f}% | "
                  f"${cell['pnl']:+,.0f} | ${cell['pnl']/span_days:+.2f} |")
    md.append("")

    # 7. Headline recommendation
    md.append("## 7. Recommended live config\n")
    sw = best.get(("ALL6", "SWEET"))
    if sw:
        tp, sl, tot, pt, wr, n = sw
        md.append(f"```")
        md.append(f"Universe filter:")
        md.append(f"  - KOL ∈ {{D, G, J, M, K, H}}")
        md.append(f"  - KOL buy size ≥ ${MIN_KOL_USD}")
        md.append(f"  - Entry +1blk mcap ∈ [$10k, $50k]")
        md.append(f"")
        md.append(f"Exit policy:")
        md.append(f"  - TP: +{int(tp*100)}%")
        md.append(f"  - SL: −{int(sl*100)}%")
        md.append(f"  - Skip first {SKIP_BLOCKS} blocks of noise")
        md.append(f"  - Max hold: {MAX_HOLD_BLK} blocks (~90s)")
        md.append(f"")
        md.append(f"Backtest: {n:,} trades over {span_days} days, {wr:.1f}% win,")
        md.append(f"          ${pt:+.2f}/trade = ${tot:+,.0f} total = ${tot/span_days:+.2f}/day")
        md.append(f"```")
        md.append(f"\nLive realization at 50-70% of backtest: "
                  f"**${tot/span_days*0.5:+.0f} to ${tot/span_days*0.7:+.0f}/day live**.")

    OUT_MD.write_text("\n".join(md))
    print(f"\nMarkdown: {OUT_MD}")

    # CSV
    with open(OUT_CSV, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["kol","mcap_bucket","best_tp","best_sl","trades","win_pct",
                    "per_trade_usd","total_usd","per_day_usd"])
        for (kn, bkt), (tp, sl, tot, pt, wr, n) in sorted(best.items()):
            w.writerow([kn, bkt, f"+{int(tp*100)}%", f"-{int(sl*100)}%",
                        n, f"{wr:.1f}", f"{pt:+.2f}", f"{tot:+.0f}",
                        f"{tot/span_days:+.2f}"])
    print(f"Best-combo CSV: {OUT_CSV}")

    print("\n" + "=" * 80)
    sw = best.get(("ALL6", "SWEET"))
    aa = best.get(("ALL6", "ALL"))
    if sw:
        tp, sl, tot, pt, wr, n = sw
        print(f"  SWEET (10k-50k mcap): TP+{int(tp*100)}% SL-{int(sl*100)}% → "
              f"${pt:+.2f}/trade × {n:,} = ${tot:+,.0f}")
        print(f"  → ${tot/span_days:+.2f}/day backtest over {span_days} days "
              f"({n/span_days:.1f} trades/day)")
    if aa:
        tp, sl, tot, pt, wr, n = aa
        print(f"  ALL mcap:             TP+{int(tp*100)}% SL-{int(sl*100)}% → "
              f"${pt:+.2f}/trade × {n:,} = ${tot:+,.0f}")
    print("=" * 80)


if __name__ == "__main__":
    main()
