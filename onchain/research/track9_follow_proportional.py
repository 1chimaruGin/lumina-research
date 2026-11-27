#!/usr/bin/env python3
"""
track9_follow_proportional.py — copy each profitable KOL at +1 block with
position = 5% of their buy (instead of fixed 0.03 BNB).

Profitable KOLs (PORTFOLIO_KOPY set): D, G, J, M, K, H.
Filter:  KOL buy ≥ $400 (quote-aware via _token_quote).
Sizing:  our_size_bnb_eq = SIZE_FRAC × KOL's BNB-equivalent buy size.
Exit:    D-kelly adaptive trail (arm=+20% trail=10% hard_SL=−30%, max 200blk).
Costs:   1% fee/side + size-aware slip + 1 gwei gas.

Also tests sizing CAPS (max BNB per trade) — without a cap, a KOL's 100 BNB
buy → our 5 BNB position, which slips ~10% on a $20k token.
"""
import csv, sys, time
from pathlib import Path
from collections import defaultdict

sys.path.insert(0, "/home/kyi/LuminaV2/onchain/launchpad-snipe/tools")
from db import get_client

BNB_USD = 640.0
FEE_PER_SIDE = 0.01
GAS_BNB = 0.00056
TOTAL_SUPPLY = 1_000_000_000
ARM_PCT = 0.20
TRAIL_PCT = 0.10
HARD_SL_PCT = 0.30
MAX_HOLD_BLK = 200
SIZE_FRAC = 0.05      # 5% of KOL's trade
SIZE_CAPS = [None, 0.10, 0.30, 0.50, 1.00]   # BNB cap variants

KOLS = {
    "0x2ce9d43d1cba6ae31d7f07bfe0098dfa2d833373": "D",
    "0x7e8fb0392542812476d9f2d0d71c01d1fa0776c5": "G",
    "0xa7d4ffc4eca3c71af150ce302560a9d04a1d2b9f": "H",
    "0x8d5624fa29526c879a1ca7560961e4c5a08089ae": "J",
    "0xa05ec35f7d1eba823cff2ed26aeaed419683742f": "K",
    "0xc2c6acd377458010713e733e1b21dd6f670d091c": "M",
}

OUT_MD  = Path("/home/kyi/LuminaV2/onchain/research/2026-05-18_follow_5pct.md")
OUT_CSV = Path("/home/kyi/LuminaV2/onchain/research/2026-05-18_follow_5pct.csv")


def mcap(qi, to, is_bnb):
    if not to or to == 0: return 0
    q = (float(qi) / float(to)) * TOTAL_SUPPLY
    return q * BNB_USD if is_bnb else q


def slip(size_bnb, mcap_usd):
    if mcap_usd <= 0: return 0.5
    return min(0.5, size_bnb / (mcap_usd / BNB_USD))


def pnl_proportional(em, ex, size_bnb):
    """PnL in USD given our position size in BNB-equivalent."""
    if em <= 0 or ex <= 0 or size_bnb <= 0: return 0.0
    si, so = slip(size_bnb, em), slip(size_bnb, ex)
    g = ex / em
    net = g * (1 - FEE_PER_SIDE - si) * (1 - FEE_PER_SIDE - so)
    return (size_bnb * net - size_bnb - GAS_BNB) * BNB_USD


def sim_adaptive(events, em, is_bnb, size_bnb):
    sl_thresh = em * (1 - HARD_SL_PCT)
    arm_thresh = em * (1 + ARM_PCT)
    armed = False
    peak = em
    last = em
    for qi, to in events:
        m = mcap(qi, to, is_bnb)
        if m <= 0: continue
        if m > em * 50 and qi < 1e15: continue
        last = m
        if m > peak: peak = m
        if not armed and peak >= arm_thresh:
            armed = True
        if m <= sl_thresh:
            return pnl_proportional(em, m, size_bnb), "sl"
        if armed and m <= peak * (1 - TRAIL_PCT):
            return pnl_proportional(em, m, size_bnb), "trail"
    return pnl_proportional(em, last, size_bnb), "end"


def main():
    c = get_client()
    c.command("SET max_memory_usage=18000000000")

    print("[1/3] Pulling qualifying buys for D + 5 profitable KOLs…")
    t0 = time.time()
    addrs = "','".join(KOLS.keys())
    buys = c.query(f"""
        SELECT b.buyer, b.token_addr, b.block,
               toFloat64(b.quote_in) AS qi, toFloat64(b.tokens_out) AS toa,
               q.is_bnb_quote AS is_bnb
        FROM token_buyers b
        INNER JOIN _token_quote q ON q.token_addr = b.token_addr
        WHERE b.is_buy = 1
          AND b.buyer IN ('{addrs}')
          AND ( (q.is_bnb_quote=1 AND toFloat64(b.quote_in)/1e18*{BNB_USD} >= 400)
             OR (q.is_bnb_quote=0 AND toFloat64(b.quote_in)/1e18           >= 400) )
    """).result_rows
    print(f"  {len(buys):,} qualifying KOL buys ({time.time()-t0:.0f}s)")

    by_kol_buys = defaultdict(list)
    tok_set = set()
    tok_isbnb = {}
    for buyer, tok, blk, qi, toa, is_bnb in buys:
        by_kol_buys[KOLS[buyer.lower()]].append((tok, blk, qi, toa, int(is_bnb)))
        tok_set.add(tok)
        tok_isbnb[tok] = int(is_bnb)
    for k, v in by_kol_buys.items():
        print(f"  {k}: {len(v):,} buys")

    print("[2/3] Pulling event windows…")
    t1 = time.time()
    BATCH = 1500
    ev_by_tok = defaultdict(list)
    toks = sorted(tok_set)
    for i in range(0, len(toks), BATCH):
        batch = toks[i:i+BATCH]
        tl = "','".join(batch)
        rows = c.query(f"""
            SELECT b.token_addr, b.block,
                   toFloat64(b.quote_in) AS qi, toFloat64(b.tokens_out) AS toa
            FROM token_buyers b
            WHERE b.token_addr IN ('{tl}')
            ORDER BY b.token_addr, b.block, b.log_index
        """).result_rows
        for tok, blk, qi, toa in rows:
            ev_by_tok[tok].append((blk, qi, toa))
    print(f"  events loaded ({time.time()-t1:.0f}s)")

    # Block-span → $/day estimate (per-KOL)
    print("[3/3] Simulating per-KOL × per-cap…")
    grid = {}  # (kol, cap) -> stats
    all_blocks = []
    for kol, kbs in by_kol_buys.items():
        for cap in SIZE_CAPS:
            pnls = []; sizes = []
            for tok, kb, qi, toa, is_bnb in kbs:
                evs = ev_by_tok.get(tok, [])
                entry = next((e for e in evs if e[0] > kb), None)
                if not entry: continue
                eb = entry[0]
                em = mcap(entry[1], entry[2], is_bnb)
                if em <= 0: continue
                # OUR size in BNB-equivalent = 5% × KOL's BNB-equiv buy size
                kol_buy_bnb_eq = (qi / 1e18) if is_bnb else (qi / 1e18) / BNB_USD
                our_size = SIZE_FRAC * kol_buy_bnb_eq
                if cap is not None: our_size = min(cap, our_size)
                if our_size <= 1e-6: continue
                post = [(q, to) for (blk, q, to) in evs
                        if blk > eb and blk - eb <= MAX_HOLD_BLK]
                pnl, _ = sim_adaptive(post, em, is_bnb, our_size)
                pnls.append(pnl); sizes.append(our_size)
                all_blocks.append(kb)
            n = len(pnls)
            total = sum(pnls)
            wins = sum(1 for p in pnls if p > 0)
            grid[(kol, cap)] = {
                "n": n, "total": total, "per_trade": total/max(1,n),
                "win_pct": 100*wins/max(1,n),
                "avg_size_bnb": sum(sizes)/max(1,len(sizes)),
                "max_size_bnb": max(sizes) if sizes else 0,
            }

    span_days = max(1, int((max(all_blocks)-min(all_blocks))*0.45/86400)) if all_blocks else 1

    # Render
    md = [f"# Track 9: follow profitable KOL at +1 block with {int(SIZE_FRAC*100)}% sizing\n"]
    md.append(f"KOLs: D, G, J, M, K, H. Filter ≥$400 (quote-aware). "
              f"Exit arm=+{int(ARM_PCT*100)}% trail={int(TRAIL_PCT*100)}% "
              f"SL=−{int(HARD_SL_PCT*100)}%. Span ≈ {span_days} days.\n")
    md.append(f"Position = {int(SIZE_FRAC*100)}% of KOL's BNB-equivalent buy, "
              f"optionally capped.\n")

    md.append("## Per-KOL × sizing-cap grid (sorted by $/day)\n")
    md.append("| KOL | cap | Trades | Win % | avg size BNB | max size BNB | $/trade | Total | $/day |")
    md.append("|---|---|---|---|---|---|---|---|---|")
    rows_sorted = sorted(grid.items(), key=lambda kv: -kv[1]["total"])
    for (kol, cap), s in rows_sorted:
        cap_s = f"{cap}" if cap else "none"
        md.append(f"| {kol} | {cap_s} | {s['n']:,} | {s['win_pct']:.1f}% | "
                  f"{s['avg_size_bnb']:.3f} | {s['max_size_bnb']:.2f} | "
                  f"${s['per_trade']:+.2f} | ${s['total']:+,.0f} | "
                  f"${s['total']/span_days:+.2f} |")
    md.append("")

    md.append("## Combined portfolio (all 6 KOLs together) per cap\n")
    md.append("| cap | Trades | Win % | $/trade | Total | $/day |")
    md.append("|---|---|---|---|---|---|")
    for cap in SIZE_CAPS:
        n = sum(grid[(k,cap)]["n"] for k in by_kol_buys)
        tot = sum(grid[(k,cap)]["total"] for k in by_kol_buys)
        wins = sum(grid[(k,cap)]["win_pct"]*grid[(k,cap)]["n"]/100 for k in by_kol_buys)
        cap_s = f"{cap}" if cap else "none"
        md.append(f"| {cap_s} | {n:,} | {100*wins/max(1,n):.1f}% | "
                  f"${tot/max(1,n):+.2f} | ${tot:+,.0f} | ${tot/span_days:+.2f} |")
    md.append("")

    md.append("## vs PORTFOLIO_KOPY (fixed 0.03 BNB)\n")
    md.append("PORTFOLIO_KOPY: $52/day backtest (USD1-contaminated; honest re-run pending).")
    md.append(f"This run uses CORRECT USD1 pricing throughout.")
    md.append("Honest live-realization haircut still applies (50-70%).")

    OUT_MD.write_text("\n".join(md))

    # CSV: per-(kol, cap) summary
    with open(OUT_CSV, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["kol","cap_bnb","trades","win_pct","avg_size_bnb",
                    "max_size_bnb","per_trade_usd","total_usd","per_day_usd"])
        for (kol, cap), s in rows_sorted:
            w.writerow([kol, cap or "none", s["n"], f"{s['win_pct']:.1f}",
                        f"{s['avg_size_bnb']:.4f}", f"{s['max_size_bnb']:.4f}",
                        f"{s['per_trade']:+.2f}", f"{s['total']:+.0f}",
                        f"{s['total']/span_days:+.2f}"])

    print(f"\nMD:  {OUT_MD}")
    print(f"CSV: {OUT_CSV}")
    print(f"\nSpan ≈ {span_days} days")
    print("=== per-KOL × cap top 12 by $/day ===")
    for (kol, cap), s in rows_sorted[:12]:
        cap_s = f"{cap}" if cap else "none"
        print(f"  {kol:<2} cap={cap_s:<5} n={s['n']:>5} win={s['win_pct']:>4.1f}% "
              f"avg_sz={s['avg_size_bnb']:.3f}BNB $/tr=${s['per_trade']:+.2f} "
              f"$/day=${s['total']/span_days:+.2f}")
    print("\n=== combined 6-KOL by cap ===")
    for cap in SIZE_CAPS:
        n = sum(grid[(k,cap)]["n"] for k in by_kol_buys)
        tot = sum(grid[(k,cap)]["total"] for k in by_kol_buys)
        wins = sum(grid[(k,cap)]["win_pct"]*grid[(k,cap)]["n"]/100 for k in by_kol_buys)
        cap_s = f"{cap}" if cap else "none"
        print(f"  cap={cap_s:<5} n={n:>5} win={100*wins/max(1,n):>4.1f}% "
              f"$/tr=${tot/max(1,n):+.2f} total=${tot:+,.0f} "
              f"$/day=${tot/span_days:+.2f}")


if __name__ == "__main__":
    main()
