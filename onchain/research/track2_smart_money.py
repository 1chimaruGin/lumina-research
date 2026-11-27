#!/usr/bin/env python3
"""
track2_smart_money.py — discover the smart-money universe beyond named KOLs.

Goal: find every wallet that buys tokens early (block 0-3) AND has positive
realized PnL across many trades. The 132 clean curated_kols is a tiny subset.
Many more profitable snipers exist on chain — they just don't have a nickname.

Algorithm:
  1. For each (wallet, token) where wallet bought in block 0-5:
       - sum BNB paid (across all wallet's BUYS on that token)
       - sum BNB received (across all wallet's SELLS on that token)
       - pnl = recv - paid  (negative if no sells yet = open position)
  2. Aggregate per wallet:
       - total trades, win rate, total pnl, median pnl per trade
  3. Filter to "smart sniper" set:
       - >= 10 trades
       - >= 40% win rate (per-token)
       - >= +$500 realized PnL
       - not in _spam_devs (75 known spam devs)
  4. Output ranked list + lift analysis (which wallets buy "winners" — tokens
     that later attract named KOLs).

Outputs:
  research/2026-05-14_track2_smart_money.csv  (wallets with stats)
  research/2026-05-14_track2_smart_money.md   (top-100 + analysis)
"""
import csv, sys, time
from pathlib import Path
from collections import defaultdict

sys.path.insert(0, "/home/kyi/LuminaV2/onchain/launchpad-snipe/tools")
from db import get_client

BNB_USD = 640.0
OUT_CSV = Path("/home/kyi/LuminaV2/onchain/research/2026-05-14_track2_smart_money.csv")
OUT_MD  = Path("/home/kyi/LuminaV2/onchain/research/2026-05-14_track2_smart_money.md")

# Filter thresholds
MIN_TRADES = 10
MIN_WIN_PCT = 40.0
MIN_TOTAL_PNL_USD = 500.0
EARLY_BLOCKS = 5    # "early" = within first 5 blocks of token creation


def main():
    c = get_client()
    c.command("SET max_memory_usage=15000000000")

    print("[1/4] Building wallet × token PnL aggregations…")
    t0 = time.time()
    c.command("DROP TABLE IF EXISTS _wallet_token_pnl")
    c.command(f"""
        CREATE TABLE _wallet_token_pnl ENGINE=MergeTree ORDER BY (buyer, token_addr) AS
        SELECT
            b.buyer,
            b.token_addr,
            sumIf(toFloat64(b.quote_in)/1e18, b.is_buy=1) AS bnb_paid,
            sumIf(toFloat64(b.quote_in)/1e18, b.is_buy=0) AS bnb_recv,
            countIf(b.is_buy=1) AS n_buys,
            countIf(b.is_buy=0) AS n_sells,
            minIf(b.block - t.create_block, b.is_buy=1) AS first_buy_offset
        FROM token_buyers b
        INNER JOIN tokens t ON t.token_addr = b.token_addr
        WHERE b.block - t.create_block <= 20
        GROUP BY b.buyer, b.token_addr
        HAVING first_buy_offset <= {EARLY_BLOCKS}
    """)
    n_pairs = c.query("SELECT count() FROM _wallet_token_pnl").result_rows[0][0]
    print(f"  {n_pairs:,} (wallet × token) early-buy aggregations ({time.time()-t0:.0f}s)")

    print("[2/4] Aggregating per-wallet stats…")
    t1 = time.time()
    c.command("DROP TABLE IF EXISTS _smart_wallet_stats")
    c.command(f"""
        CREATE TABLE _smart_wallet_stats ENGINE=MergeTree ORDER BY total_pnl_usd AS
        SELECT
            buyer,
            count() AS n_trades,
            countIf(bnb_recv > bnb_paid) AS n_wins,
            countIf(n_sells > 0) AS n_realized,
            100.0 * countIf(bnb_recv > bnb_paid) / count() AS win_pct,
            sum(bnb_recv - bnb_paid) AS total_pnl_bnb,
            sum(bnb_recv - bnb_paid) * {BNB_USD} AS total_pnl_usd,
            quantile(0.5)(bnb_recv - bnb_paid) * {BNB_USD} AS median_pnl_usd,
            sum(bnb_paid) AS total_bnb_deployed,
            avg(first_buy_offset) AS avg_entry_offset
        FROM _wallet_token_pnl
        GROUP BY buyer
        HAVING count() >= {MIN_TRADES}
    """)
    n_wallets = c.query("SELECT count() FROM _smart_wallet_stats").result_rows[0][0]
    print(f"  {n_wallets:,} wallets with ≥ {MIN_TRADES} early-buy trades "
          f"({time.time()-t1:.0f}s)")

    print(f"[3/4] Filtering to smart snipers (win% ≥ {MIN_WIN_PCT}, pnl ≥ ${MIN_TOTAL_PNL_USD})…")
    t2 = time.time()
    smart_rows = c.query(f"""
        SELECT buyer, n_trades, n_wins, n_realized, win_pct,
               total_pnl_bnb, total_pnl_usd, median_pnl_usd,
               total_bnb_deployed, avg_entry_offset
        FROM _smart_wallet_stats
        WHERE win_pct >= {MIN_WIN_PCT}
          AND total_pnl_usd >= {MIN_TOTAL_PNL_USD}
          AND buyer NOT IN (SELECT dev_wallet FROM _spam_devs)
        ORDER BY total_pnl_usd DESC
    """).result_rows
    print(f"  {len(smart_rows):,} smart-sniper wallets ({time.time()-t2:.0f}s)")

    # Are any of the 132 clean KOLs in here?
    kol_rows = c.query("SELECT wallet FROM _kol_clean").result_rows
    kol_set = {r[0].lower() for r in kol_rows}
    smart_set = {r[0].lower() for r in smart_rows}
    overlap = kol_set & smart_set
    new_snipers = smart_set - kol_set
    print(f"  Of {len(smart_set):,} smart snipers, {len(overlap):,} are clean KOLs, "
          f"{len(new_snipers):,} are NEW (not in any KOL list)")

    # Save full set as a CH table for downstream use
    c.command("DROP TABLE IF EXISTS _smart_snipers")
    c.command("""
        CREATE TABLE _smart_snipers ENGINE=MergeTree ORDER BY wallet AS
        SELECT s.buyer AS wallet, s.n_trades, s.win_pct, s.total_pnl_usd
        FROM _smart_wallet_stats s
        WHERE s.win_pct >= 40 AND s.total_pnl_usd >= 500
          AND s.buyer NOT IN (SELECT dev_wallet FROM _spam_devs)
    """)

    print("[4/4] Writing outputs…")
    # CSV: all smart snipers
    with open(OUT_CSV, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["rank","wallet","is_known_kol","n_trades","n_wins","n_realized",
                    "win_pct","total_pnl_bnb","total_pnl_usd","median_pnl_usd",
                    "total_bnb_deployed","avg_entry_offset"])
        for i, r in enumerate(smart_rows, 1):
            (buyer, nt, nw, nr, wp, pnl_b, pnl_u, med_u, dep, off) = r
            w.writerow([i, buyer, int(buyer.lower() in kol_set), nt, nw, nr,
                        f"{wp:.1f}", f"{pnl_b:.4f}", f"{pnl_u:.0f}", f"{med_u:.2f}",
                        f"{dep:.2f}", f"{off:.1f}"])

    # MD: top 100 + analysis
    md = ["# Track 2: Smart-money universe discovery — 2026-05-14\n"]
    md.append(f"Definition: wallet bought ≥ {MIN_TRADES} tokens within first "
              f"{EARLY_BLOCKS} blocks of creation, has ≥ {MIN_WIN_PCT}% win rate "
              f"(per-token realized PnL > 0), ≥ ${MIN_TOTAL_PNL_USD} cumulative PnL, "
              f"NOT in _spam_devs blacklist.\n")
    md.append(f"## Headline\n")
    md.append(f"- **{n_wallets:,} wallets** with ≥ {MIN_TRADES} early-buy trades")
    md.append(f"- **{len(smart_rows):,} smart snipers** pass all filters")
    md.append(f"- **{len(overlap):,}** are already in our 132 clean-KOL set")
    md.append(f"- **{len(new_snipers):,} NEW snipers** — not previously tracked\n")
    md.append(f"## Top 50 by realized PnL\n")
    md.append("| Rank | Wallet | KOL? | Trades | Win % | Realized | Total PnL $ | Median $ | Deployed BNB |")
    md.append("|---|---|---|---|---|---|---|---|---|")
    for i, r in enumerate(smart_rows[:50], 1):
        (buyer, nt, nw, nr, wp, pnl_b, pnl_u, med_u, dep, off) = r
        kol_tag = "✓" if buyer.lower() in kol_set else ""
        md.append(f"| {i} | `{buyer[:14]}…` | {kol_tag} | {nt} | {wp:.1f}% | "
                  f"{nr} | ${pnl_u:,.0f} | ${med_u:+.2f} | {dep:.1f} |")
    md.append("")
    md.append(f"## Distribution\n")
    md.append(f"- Wallets with win% ≥ 60%: {sum(1 for r in smart_rows if r[4] >= 60)}")
    md.append(f"- Wallets with win% ≥ 70%: {sum(1 for r in smart_rows if r[4] >= 70)}")
    md.append(f"- Wallets with pnl ≥ $10k: {sum(1 for r in smart_rows if r[6] >= 10000)}")
    md.append(f"- Wallets with pnl ≥ $100k: {sum(1 for r in smart_rows if r[6] >= 100000)}")
    md.append(f"- Wallets with pnl ≥ $1M:   {sum(1 for r in smart_rows if r[6] >= 1000000)}")
    md.append("")
    md.append("## Applications\n")
    md.append("1. Replace `_kol_clean` (132 wallets) with `_smart_snipers` "
              f"({len(smart_rows)} wallets) as the 'tracked snipers' set in the scorer.")
    md.append("2. Build a per-wallet copy strategy for top-10 snipers (analogous "
              "to D-kelly).")
    md.append("3. Use smart-sniper presence in block 0-3 as a stronger filter than "
              "clean-KOL presence (Signal A in launchpad scorer).")
    md.append("")
    md.append(f"\nFull list: `{OUT_CSV}`  ({len(smart_rows):,} wallets)")
    md.append(f"\nCH table: `lumina._smart_snipers`  (use as drop-in replacement for `_kol_clean`)")

    OUT_MD.write_text("\n".join(md))
    print(f"\nMD: {OUT_MD}")
    print(f"CSV: {OUT_CSV}")
    print("\n=== Headline ===")
    print(f"  {n_wallets:,} wallets had ≥{MIN_TRADES} early-buy trades")
    print(f"  {len(smart_rows):,} pass smart-sniper filters (win≥{MIN_WIN_PCT}%, pnl≥${MIN_TOTAL_PNL_USD})")
    print(f"  {len(overlap):,} overlap with 132 named KOLs")
    print(f"  {len(new_snipers):,} NEW snipers discovered")
    print(f"  Top wallet: {smart_rows[0][0][:14]}… "
          f"PnL ${smart_rows[0][6]:,.0f} / {smart_rows[0][1]} trades / {smart_rows[0][4]:.1f}% win")


if __name__ == "__main__":
    main()
