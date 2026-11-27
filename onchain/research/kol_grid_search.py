"""
kol_grid_search.py — TP/SL grid search across mcap buckets for KOL copy trades.

Same setup as kol_per_trade_export.py:
  - Copy at +1 block after KOL BUY
  - KOL buy ≥ $400
  - Position 0.03 BNB, 1% fee/side, size-aware slip, 1 gwei gas
  - Skip window: 10 blocks (proven optimal vs 20 in earlier run)
  - Max hold: 200 blocks

Grid:
  TP ∈ {0.10, 0.15, 0.20, 0.25, 0.30, 0.40, 0.50}
  SL ∈ {0.05, 0.10, 0.15, 0.20, 0.30}
  → 35 combos per trade

Mcap buckets (entry +1blk mcap, USD):
  <5k, 5k-10k, 10k-20k, 20k-50k, 50k+

Output:
  research/2026-05-03_kol_grid_search.md (aggregated tables)
  research/2026-05-03_kol_grid_best.csv (best combo per KOL × mcap-bucket)
"""
import csv, sys, time
from pathlib import Path
from collections import defaultdict
from datetime import timezone, timedelta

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
JST = timezone(timedelta(hours=9))

TP_GRID = [0.10, 0.15, 0.20, 0.25, 0.30, 0.40, 0.50]
SL_GRID = [0.05, 0.10, 0.15, 0.20, 0.30]

MCAP_BUCKETS = [
    ("<5k",      0,        5000),
    ("5k-10k",   5000,     10000),
    ("10k-20k",  10000,    20000),
    ("20k-50k",  20000,    50000),
    ("50k+",     50000,    1e15),
]

OUT_MD  = Path("/home/kyi/LuminaV2/onchain/research/2026-05-03_kol_grid_search.md")
OUT_CSV = Path("/home/kyi/LuminaV2/onchain/research/2026-05-03_kol_grid_best.csv")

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
KOL_SET = set(KOL_WALLETS.keys())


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

    print("Loading KOL buys ≥ $400…")
    t0 = time.time()
    kol_list_sql = "','".join(KOL_SET)
    kol_buys = c.query(f"""
        SELECT b.token_addr, b.buyer, b.block,
               toFloat64(b.quote_in)/1e18 AS qi_bnb,
               toFloat64(b.tokens_out) AS to_amt
        FROM token_buyers b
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

    # Pre-compute per-trade entry mcap + events_after
    print("Pre-computing entry data…")
    trades = []  # (kol_name, entry_mcap, events_after_offset_qi_to)
    for tok, buyer, blk, qi_bnb, to_amt in kol_buys:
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
        if plus1 is None:
            continue
        em = mcap(plus1[1], plus1[2])
        if em <= 0:
            continue
        trades.append((kol_name, em, events_after))
    print(f"  {len(trades):,} simulatable trades")

    # Grid simulate
    print(f"Simulating {len(TP_GRID)*len(SL_GRID)} grid cells × {len(trades):,} trades…")
    t2 = time.time()
    # Aggregations:
    #   {(kol, bucket, tp, sl): [pnl, ...]}
    by_cell = defaultdict(lambda: {"n": 0, "pnl": 0.0, "wins": 0})

    for kn, em, events_after in trades:
        bkt = bucket_of(em)
        for tp in TP_GRID:
            for sl in SL_GRID:
                pnl, _ = simulate(events_after, em, tp, sl)
                cell = by_cell[(kn, bkt, tp, sl)]
                cell["n"] += 1
                cell["pnl"] += pnl
                if pnl > 0:
                    cell["wins"] += 1
                # Also aggregate ALL-KOL row
                cell_all = by_cell[("ALL", bkt, tp, sl)]
                cell_all["n"] += 1
                cell_all["pnl"] += pnl
                if pnl > 0:
                    cell_all["wins"] += 1
                # Also bucket=ALL
                cell_b = by_cell[(kn, "ALL", tp, sl)]
                cell_b["n"] += 1
                cell_b["pnl"] += pnl
                if pnl > 0:
                    cell_b["wins"] += 1
                # ALL × ALL
                cell_aa = by_cell[("ALL", "ALL", tp, sl)]
                cell_aa["n"] += 1
                cell_aa["pnl"] += pnl
                if pnl > 0:
                    cell_aa["wins"] += 1
    print(f"  grid done ({time.time()-t2:.1f}s)")

    # Best (TP,SL) per (KOL, bucket)
    best = {}  # (kol, bucket) → (tp, sl, total_pnl, $/trade, win%, n)
    keys = sorted({(k, b) for (k, b, _tp, _sl) in by_cell.keys()})
    for kol, bkt in keys:
        cands = [((tp, sl), by_cell[(kol, bkt, tp, sl)])
                 for tp in TP_GRID for sl in SL_GRID
                 if (kol, bkt, tp, sl) in by_cell]
        if not cands: continue
        best_tp_sl, best_cell = max(cands, key=lambda x: x[1]["pnl"])
        best[(kol, bkt)] = (best_tp_sl[0], best_tp_sl[1],
                            best_cell["pnl"], best_cell["pnl"]/max(1,best_cell["n"]),
                            100*best_cell["wins"]/max(1,best_cell["n"]),
                            best_cell["n"])

    # ─── Render Markdown ──────────────────────────────────────────────
    md = ["# KOL copy-trade grid search (2026-05-03)\n"]
    md.append("Setup:")
    md.append(f"- Copy at +1 block after each named KOL BUY (size ≥ ${MIN_KOL_USD})")
    md.append(f"- Position: {SIZE_BNB} BNB · 1% fee/side · size-aware slip · "
              f"1 gwei gas (${GAS_BNB*BNB_USD:.2f}/RT)")
    md.append(f"- Skip first {SKIP_BLOCKS} blocks of noise · max hold {MAX_HOLD_BLK} blocks")
    md.append(f"- Grid: TP ∈ {TP_GRID}, SL ∈ {SL_GRID}")
    md.append(f"- Mcap buckets at entry: {[b[0] for b in MCAP_BUCKETS]}")
    md.append(f"- Sample: **{len(trades):,} copyable KOL buys**\n")

    # 1. ALL-KOL × ALL-mcap grid
    md.append("## 1. ALL KOLs × ALL mcap — $/trade matrix\n")
    md.append("Rows = SL, Columns = TP\n")
    md.append("|       | " + " | ".join(f"TP {int(tp*100):>2}%" for tp in TP_GRID) + " |")
    md.append("|" + "---|" * (len(TP_GRID)+1))
    for sl in SL_GRID:
        row = [f"SL {int(sl*100):>2}%"]
        for tp in TP_GRID:
            c_ = by_cell.get(("ALL", "ALL", tp, sl))
            if c_:
                pt = c_["pnl"] / max(1, c_["n"])
                row.append(f"**${pt:+.2f}**" if pt > 0 else f"${pt:+.2f}")
            else:
                row.append("—")
        md.append("| " + " | ".join(row) + " |")
    md.append("")

    # 2. Per-mcap-bucket aggregate (best combo per bucket)
    md.append("## 2. Best (TP, SL) per mcap bucket — ALL KOLs combined\n")
    md.append("| Bucket | Trades | Best TP | Best SL | $/trade | Win % | Total |")
    md.append("|---|---|---|---|---|---|---|")
    for bname, _, _ in MCAP_BUCKETS:
        b = best.get(("ALL", bname))
        if not b: continue
        tp, sl, tot, pt, wr, n = b
        md.append(f"| {bname} | {n:,} | **+{int(tp*100)}%** | **−{int(sl*100)}%** "
                  f"| **${pt:+.2f}** | {wr:.1f}% | ${tot:+,.0f} |")
    md.append("")

    # 3. Per-KOL × per-bucket best combo
    md.append("## 3. Best (TP, SL) per (KOL, mcap bucket)\n")
    md.append("Only showing positive-EV cells.\n")
    md.append("| KOL | Mcap | Trades | TP | SL | $/trade | Win % | Total |")
    md.append("|---|---|---|---|---|---|---|---|")
    sorted_keys = sorted(best.keys(), key=lambda k: -best[k][2])
    for (kol, bkt) in sorted_keys:
        tp, sl, tot, pt, wr, n = best[(kol, bkt)]
        if kol == "ALL" or bkt == "ALL": continue
        if pt <= 0: continue
        md.append(f"| {kol} | {bkt} | {n:,} | +{int(tp*100)}% | −{int(sl*100)}% "
                  f"| ${pt:+.2f} | {wr:.1f}% | ${tot:+,.0f} |")
    md.append("")

    # 4. Per-KOL: best across all buckets
    md.append("## 4. Per-KOL: best single-config across all mcap (sorted by $/trade)\n")
    md.append("| KOL | Trades | Best TP | Best SL | $/trade | Win % | Total |")
    md.append("|---|---|---|---|---|---|---|")
    per_kol = []
    for kn in sorted(KOL_WALLETS.values()) + ["ALL"]:
        b = best.get((kn, "ALL"))
        if b:
            per_kol.append((kn, *b))
    per_kol.sort(key=lambda x: -x[4])  # by $/trade desc
    for kn, tp, sl, tot, pt, wr, n in per_kol:
        tag = "**" if pt > 0 else ""
        md.append(f"| {tag}{kn}{tag} | {n:,} | +{int(tp*100)}% | −{int(sl*100)}% "
                  f"| {tag}${pt:+.2f}{tag} | {wr:.1f}% | ${tot:+,.0f} |")
    md.append("")

    # 5. Mcap effect: <10k vs ≥10k (user's specific request)
    md.append("## 5. Mcap split: <10k vs ≥10k (collapsed buckets, ALL KOLs)\n")
    # Recompute by collapsing buckets
    collapsed = defaultdict(lambda: {"n": 0, "pnl": 0.0, "wins": 0})
    for (kol, bkt, tp, sl), c_ in by_cell.items():
        if kol != "ALL" or bkt == "ALL": continue
        cls = "<10k" if bkt in ("<5k", "5k-10k") else "≥10k"
        s = collapsed[(cls, tp, sl)]
        s["n"] += c_["n"]
        s["pnl"] += c_["pnl"]
        s["wins"] += c_["wins"]

    for cls in ["<10k", "≥10k"]:
        md.append(f"\n### Mcap {cls}\n")
        md.append("|       | " + " | ".join(f"TP {int(tp*100):>2}%" for tp in TP_GRID) + " |")
        md.append("|" + "---|" * (len(TP_GRID)+1))
        for sl in SL_GRID:
            row = [f"SL {int(sl*100):>2}%"]
            for tp in TP_GRID:
                s = collapsed.get((cls, tp, sl))
                if s and s["n"]:
                    pt = s["pnl"] / s["n"]
                    cell = f"**${pt:+.2f}**" if pt > 0 else f"${pt:+.2f}"
                    row.append(cell)
                else:
                    row.append("—")
            md.append("| " + " | ".join(row) + " |")
        # best for this class
        best_cls = None
        for tp in TP_GRID:
            for sl in SL_GRID:
                s = collapsed.get((cls, tp, sl))
                if not s or not s["n"]: continue
                pt = s["pnl"] / s["n"]
                if best_cls is None or pt > best_cls[2]:
                    best_cls = (tp, sl, pt, s["pnl"], s["n"], s["wins"])
        if best_cls:
            tp, sl, pt, tot, n, w = best_cls
            md.append(f"\nBest: TP=+{int(tp*100)}% SL=−{int(sl*100)}% → "
                      f"**${pt:+.2f}/trade**, {n:,} trades, "
                      f"{100*w/n:.1f}% win, total ${tot:+,.0f}")

    OUT_MD.write_text("\n".join(md))
    print(f"\nMarkdown: {OUT_MD}")

    # CSV: best combo per (KOL, bucket)
    with open(OUT_CSV, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["kol", "mcap_bucket", "best_tp", "best_sl",
                    "trades", "win_pct", "per_trade_usd", "total_usd"])
        for (kn, bkt), (tp, sl, tot, pt, wr, n) in sorted(best.items()):
            w.writerow([kn, bkt, f"+{int(tp*100)}%", f"-{int(sl*100)}%",
                        n, f"{wr:.1f}", f"{pt:+.2f}", f"{tot:+.0f}"])
    print(f"Best-combo CSV: {OUT_CSV}")

    # stdout summary
    print("\n" + "=" * 80)
    aa = by_cell.get(("ALL", "ALL", 0.20, 0.10))
    if aa:
        print(f"  Baseline (TP+20%, SL-10%, all mcap): "
              f"${aa['pnl']/aa['n']:+.2f}/trade × {aa['n']:,} = ${aa['pnl']:+,.0f}")
    best_all = best.get(("ALL", "ALL"))
    if best_all:
        tp, sl, tot, pt, wr, n = best_all
        print(f"  GRID BEST (ALL KOLs, ALL mcap): TP+{int(tp*100)}% SL-{int(sl*100)}% "
              f"→ ${pt:+.2f}/trade × {n:,} = ${tot:+,.0f}")
    print("=" * 80)


if __name__ == "__main__":
    main()
