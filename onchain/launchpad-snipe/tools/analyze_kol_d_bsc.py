"""
analyze_kol_d_bsc.py — deep behavioral analysis of KOL D on BSC fourmeme.

Uses full bonding-curve event data (lumina.token_buyers) to compute REAL
metrics including approximate PnL per token (BNB-in vs BNB-out).

Output: launchpad-snipe/data/kol_d_bsc_profile.csv (per-token aggregates)
        launchpad-snipe/data/kol_d_bsc_summary.md  (human report)
"""
import sys, os, csv, json
from collections import defaultdict
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from db import get_client

KOL_D = "0x2ce9d43d1cba6ae31d7f07bfe0098dfa2d833373"
BNB_USD_RECENT = 640.0  # rough; for ballpark USD figures
ROOT = Path("/home/kyi/LuminaV2/onchain/launchpad-snipe")
OUT_DIR = ROOT / "data"


def quantile(xs, q):
    if not xs: return 0
    s = sorted(xs)
    return s[int(q * (len(s) - 1))]


def main():
    c = get_client()
    c.command("SET max_memory_usage = 15000000000")

    print("Pulling KOL D's per-token aggregate stats…")
    # Per-token: D's first buy, last sell, total BNB in/out, n_buys/n_sells
    # Plus token metadata + co-KOLs from features_mig + curated KOL list
    rows = c.query(f"""
        WITH d_events AS (
            SELECT b.token_addr,
                   sum(if(b.is_buy=1, b.quote_in, 0)) / 1e18  AS bnb_in,
                   sum(if(b.is_buy=0, b.quote_in, 0)) / 1e18  AS bnb_out,
                   sum(b.is_buy)                              AS n_buys,
                   sum(if(b.is_buy=0, 1, 0))                  AS n_sells,
                   min(if(b.is_buy=1, b.block, NULL))         AS first_buy_block,
                   max(if(b.is_buy=0, b.block, NULL))         AS last_sell_block,
                   min(b.block)                               AS first_event_block,
                   max(b.block)                               AS last_event_block
            FROM lumina.token_buyers b
            WHERE b.buyer = '{KOL_D}'
            GROUP BY b.token_addr
        )
        SELECT
            d.token_addr,
            d.bnb_in,  d.bnb_out,
            d.n_buys,  d.n_sells,
            d.first_buy_block,
            d.last_sell_block,
            ts.dev_wallet,
            ts.first_block        AS launch_block,
            ts.last_block,
            ts.migrated,
            ts.bnb_in_total       AS token_total_bnb_in,
            ts.n_unique_buyers,
            f.tier                AS dev_tier,
            f.curated_kols_b10
        FROM d_events d
        LEFT JOIN lumina.token_summary ts ON d.token_addr = ts.token_addr
        LEFT JOIN lumina.features_mig  f  ON d.token_addr = f.token_addr
        ORDER BY d.bnb_in DESC
    """).result_rows

    print(f"  {len(rows):,} unique tokens D traded")

    # Convert to dicts
    tokens = []
    for r in rows:
        tokens.append({
            "token": r[0],
            "bnb_in": float(r[1] or 0),
            "bnb_out": float(r[2] or 0),
            "n_buys": int(r[3] or 0),
            "n_sells": int(r[4] or 0),
            "first_buy_block": int(r[5]) if r[5] else None,
            "last_sell_block": int(r[6]) if r[6] else None,
            "dev": r[7] or "",
            "launch_block": int(r[8]) if r[8] else None,
            "last_event_block": int(r[9]) if r[9] else None,
            "migrated": int(r[10] or 0),
            "token_total_bnb": float(r[11] or 0),
            "n_unique_buyers": int(r[12] or 0),
            "dev_tier": r[13] or "?",
            "curated_kols_b10": int(r[14] or 0),
        })

    # ─── Aggregate metrics ─────────────────────────────────────
    n_tokens = len(tokens)
    total_buys  = sum(t["n_buys"] for t in tokens)
    total_sells = sum(t["n_sells"] for t in tokens)
    total_bnb_in  = sum(t["bnb_in"] for t in tokens)
    total_bnb_out = sum(t["bnb_out"] for t in tokens)
    net_pnl_bnb   = total_bnb_out - total_bnb_in
    n_migrated    = sum(t["migrated"] for t in tokens)
    n_complete = sum(1 for t in tokens if t["bnb_in"] > 0 and t["bnb_out"] > 0)
    n_pure_buy   = sum(1 for t in tokens if t["bnb_out"] == 0 and t["bnb_in"] > 0)  # bagheld
    n_pure_sell  = sum(1 for t in tokens if t["bnb_in"]  == 0 and t["bnb_out"] > 0) # got airdrop?
    n_a_elite_devs    = sum(1 for t in tokens if t["dev_tier"] == "A_elite")
    n_kol_rush_tokens = sum(1 for t in tokens if t["curated_kols_b10"] >= 5)

    # Per-token PnL
    per_token_pnl = []
    for t in tokens:
        if t["bnb_in"] > 0:
            per_token_pnl.append((t["token"], t["bnb_out"] - t["bnb_in"], t))

    winning   = [(tok, p, t) for tok, p, t in per_token_pnl if p > 0]
    losing    = [(tok, p, t) for tok, p, t in per_token_pnl if p < 0]
    breakeven = [(tok, p, t) for tok, p, t in per_token_pnl if p == 0]

    # ─── Per-token CSV ─────────────────────────────────────────
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    csv_path = OUT_DIR / "kol_d_bsc_profile.csv"
    with open(csv_path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["token", "bnb_in", "bnb_out", "pnl_bnb", "pnl_usd",
                    "n_buys", "n_sells", "first_buy_block", "last_sell_block",
                    "blocks_held", "secs_held", "blocks_after_launch",
                    "secs_after_launch", "dev_tier", "curated_kols_b10",
                    "migrated", "token_total_bnb", "n_unique_buyers"])
        for t in tokens:
            pnl = t["bnb_out"] - t["bnb_in"]
            blocks_held = (t["last_sell_block"] - t["first_buy_block"]) \
                if (t["first_buy_block"] and t["last_sell_block"]) else None
            blocks_after_launch = (t["first_buy_block"] - t["launch_block"]) \
                if (t["first_buy_block"] and t["launch_block"]) else None
            w.writerow([
                t["token"], f"{t['bnb_in']:.6f}", f"{t['bnb_out']:.6f}",
                f"{pnl:.6f}", f"{pnl * BNB_USD_RECENT:.2f}",
                t["n_buys"], t["n_sells"],
                t["first_buy_block"] or "", t["last_sell_block"] or "",
                blocks_held or "",
                f"{blocks_held*0.45:.1f}" if blocks_held else "",
                blocks_after_launch if blocks_after_launch is not None else "",
                f"{blocks_after_launch*0.45:.1f}" if blocks_after_launch is not None else "",
                t["dev_tier"], t["curated_kols_b10"],
                t["migrated"], f"{t['token_total_bnb']:.2f}", t["n_unique_buyers"]
            ])

    # ─── Build holdings/timing distributions ───────────────────
    holds_blocks = []
    age_at_entry = []
    bnb_per_buy_token = []  # bnb_in per token (position size proxy)
    for t in tokens:
        if t["first_buy_block"] and t["last_sell_block"]:
            holds_blocks.append(t["last_sell_block"] - t["first_buy_block"])
        if t["first_buy_block"] and t["launch_block"]:
            age_at_entry.append(t["first_buy_block"] - t["launch_block"])
        if t["bnb_in"] > 0:
            bnb_per_buy_token.append(t["bnb_in"])

    # Top winners / losers
    winning.sort(key=lambda x: -x[1])
    losing.sort (key=lambda x: x[1])

    # ─── Co-KOL analysis ───────────────────────────────────────
    # For each D token, who else traded it (curated KOLs)?
    print("Pulling co-KOL data for D's tokens…")
    tokens_str = "','".join(t["token"] for t in tokens)
    co_kol = c.query(f"""
        SELECT b.token_addr, b.buyer, count(*) as n_evts
        FROM lumina.token_buyers b
        INNER JOIN lumina._curated_kols ck ON b.buyer = ck.wallet
        WHERE b.token_addr IN ('{tokens_str}')
          AND b.buyer != '{KOL_D}'
        GROUP BY b.token_addr, b.buyer
    """).result_rows
    other_kols_per_token = defaultdict(set)
    for tok, buyer, _ in co_kol:
        other_kols_per_token[tok].add(buyer)
    n_co_kol_dist = defaultdict(int)
    for t in tokens:
        n_co = len(other_kols_per_token.get(t["token"], set()))
        n_co_kol_dist[n_co] += 1

    # ─── Print summary ─────────────────────────────────────────
    print()
    print("=" * 70)
    print(f"KOL D — BSC fourmeme  ({KOL_D})")
    print(f"487-day window: blocks 45M → 95M (Dec 2024 – Apr 2026)")
    print("=" * 70)
    print()
    print(f"OVERALL ACTIVITY")
    print(f"  Distinct tokens:        {n_tokens:,}")
    print(f"  Total events:           {total_buys + total_sells:,}")
    print(f"  Buys:                   {total_buys:,}")
    print(f"  Sells:                  {total_sells:,}")
    print(f"  Buy/sell ratio:         {total_buys/max(1,total_sells):.2f}")
    print(f"  Daily rate:             {n_tokens/487:.1f} tokens/day, "
          f"{(total_buys+total_sells)/487:.1f} events/day")
    print()
    print(f"POSITION SIZING")
    if bnb_per_buy_token:
        print(f"  BNB invested per token:")
        print(f"    p10={quantile(bnb_per_buy_token, 0.10):.4f}")
        print(f"    p25={quantile(bnb_per_buy_token, 0.25):.4f}")
        print(f"    p50={quantile(bnb_per_buy_token, 0.50):.4f}")
        print(f"    p75={quantile(bnb_per_buy_token, 0.75):.4f}")
        print(f"    p90={quantile(bnb_per_buy_token, 0.90):.4f}")
        print(f"    p99={quantile(bnb_per_buy_token, 0.99):.4f}")
        print(f"    max={max(bnb_per_buy_token):.2f}")
        print(f"  Total BNB deployed:    {total_bnb_in:.2f} BNB (~${total_bnb_in*BNB_USD_RECENT:,.0f})")
    print()
    print(f"PROFIT (lifetime, raw bonding-curve PnL — pre-fees)")
    print(f"  Total BNB in:           {total_bnb_in:.2f} BNB")
    print(f"  Total BNB out:          {total_bnb_out:.2f} BNB")
    print(f"  Net PnL:                {net_pnl_bnb:+.2f} BNB  (~${net_pnl_bnb*BNB_USD_RECENT:+,.0f})")
    print(f"  PnL/day:                {net_pnl_bnb/487:.4f} BNB  (~${net_pnl_bnb/487*BNB_USD_RECENT:+,.0f})")
    print()
    print(f"WIN RATE")
    print(f"  Tokens with both buy+sell:     {n_complete:,}")
    print(f"  Pure-buy (held forever):       {n_pure_buy:,}  ← bags / late entries")
    print(f"  Pure-sell (received airdrop?): {n_pure_sell:,}")
    if per_token_pnl:
        print(f"  Winning tokens:                {len(winning):,} ({100*len(winning)/len(per_token_pnl):.1f}%)")
        print(f"  Losing tokens:                 {len(losing):,} ({100*len(losing)/len(per_token_pnl):.1f}%)")
        print(f"  Breakeven:                     {len(breakeven):,}")
    print(f"  Tokens that migrated to PCS:   {n_migrated:,} ({100*n_migrated/n_tokens:.1f}%)")
    print()
    if holds_blocks:
        print(f"HOLD TIME (first buy → last sell)")
        for q, label in [(0.10, "p10"), (0.25, "p25"), (0.50, "p50"),
                         (0.75, "p75"), (0.90, "p90"), (0.99, "p99")]:
            v = quantile(holds_blocks, q)
            secs = v * 0.45
            if secs < 60:   t_str = f"{secs:.0f}s"
            elif secs < 3600: t_str = f"{secs/60:.1f}m"
            elif secs < 86400: t_str = f"{secs/3600:.1f}h"
            else: t_str = f"{secs/86400:.1f}d"
            print(f"  {label}: {v:>8,} blocks  ({t_str})")
        print()
    if age_at_entry:
        print(f"TOKEN AGE AT FIRST BUY (blocks since launch)")
        for q, label in [(0.10, "p10"), (0.25, "p25"), (0.50, "p50"),
                         (0.75, "p75"), (0.90, "p90"), (0.99, "p99")]:
            v = quantile(age_at_entry, q)
            secs = v * 0.45
            if secs < 60:   t_str = f"{secs:.1f}s"
            elif secs < 3600: t_str = f"{secs/60:.1f}m"
            elif secs < 86400: t_str = f"{secs/3600:.1f}h"
            else: t_str = f"{secs/86400:.1f}d"
            print(f"  {label}: {v:>8,} blocks  ({t_str})")
        print()

    # Dev quality preference
    print("DEV TIER PREFERENCE OF D'S TOKENS")
    tier_n = defaultdict(int); tier_pnl = defaultdict(float)
    for t in tokens:
        tier_n[t["dev_tier"]] += 1
        tier_pnl[t["dev_tier"]] += (t["bnb_out"] - t["bnb_in"])
    for tier in sorted(tier_n, key=lambda x: -tier_n[x]):
        print(f"  {tier:<12} n={tier_n[tier]:>5}  net_PnL={tier_pnl[tier]:>+8.2f} BNB")
    print()

    # Co-KOL distribution
    print("CO-KOL CONVERGENCE (other curated KOLs in same tokens)")
    for n in sorted(n_co_kol_dist.keys())[:12]:
        print(f"  {n} other KOLs: {n_co_kol_dist[n]:>5} tokens")
    print()

    # Top 10 winners / losers
    print("=== TOP 10 WINNING TOKENS for D ===")
    print(f"{'token':<15} {'in':>8} {'out':>8} {'pnl':>9} {'tier':>9} {'co_kol':>7} {'mig':>4}")
    for tok, pnl, t in winning[:10]:
        print(f"  {tok[:13]:<13} {t['bnb_in']:>8.3f} {t['bnb_out']:>8.3f} "
              f"{pnl:>+9.3f} {t['dev_tier']:>9} {t['curated_kols_b10']:>7} {t['migrated']:>4}")
    print()
    print("=== TOP 10 LOSING TOKENS for D ===")
    for tok, pnl, t in losing[:10]:
        print(f"  {tok[:13]:<13} {t['bnb_in']:>8.3f} {t['bnb_out']:>8.3f} "
              f"{pnl:>+9.3f} {t['dev_tier']:>9} {t['curated_kols_b10']:>7} {t['migrated']:>4}")
    print()
    print(f"Wrote per-token CSV → {csv_path}")


if __name__ == "__main__":
    main()
