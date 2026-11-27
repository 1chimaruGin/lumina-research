#!/usr/bin/env python3
"""
track2_smart_money_discovery.py — find ALL profitable early-buyer wallets on four.meme.

Beyond the 132 curated KOLs, there are likely 1000s of profitable snipers we're missing.
For each wallet that bought tokens in block 0-5 historically, compute:
  - n_trades (must be >= 10 for statistical confidence)
  - realized_pnl_bnb (sum of sells - sum of buys per token, summed across all)
  - win_rate (fraction of tokens with positive PnL)
  - avg_pct_pnl per token

Filter to wallets with: n_trades >= 10, win_rate >= 0.40, realized_pnl > 0.5 BNB.

This gives the "expanded smart-money set" that we can use as a stronger sniper-detection
signal in the launchpad scorer.

Uses local lumina.token_buyers (14-day-stale but rich history).
"""
import csv, sys, time
from pathlib import Path
from collections import defaultdict

sys.path.insert(0, "/home/kyi/LuminaV2/onchain/launchpad-snipe/tools")
from db import get_client

OUT_CSV = Path("/home/kyi/LuminaV2/onchain/research/2026-05-14_smart_money.csv")
OUT_MD  = Path("/home/kyi/LuminaV2/onchain/research/2026-05-14_smart_money.md")


def main():
    c = get_client()
    c.command("SET max_memory_usage=15000000000")

    # Step 1 — aggregate per-wallet per-token P&L for wallets that bought in block 0-5
    print("[1/3] Computing per-wallet realized PnL on early-buy tokens…")
    t0 = time.time()

    # Find every wallet that bought any token within first 5 blocks of its creation.
    # Then sum BNB paid (buys) and BNB received (sells) per (wallet, token).
    # Then aggregate across tokens per wallet.
    c.command("DROP TABLE IF EXISTS _wallet_token_pnl")
    c.command("""
        CREATE TABLE _wallet_token_pnl ENGINE=MergeTree ORDER BY (wallet)
        AS
        SELECT
            tb.buyer AS wallet,
            tb.token_addr AS token,
            sumIf(toFloat64(tb.quote_in)/1e18, tb.is_buy=1) AS paid_bnb,
            sumIf(toFloat64(tb.quote_in)/1e18, tb.is_buy=0) AS recv_bnb,
            minIf(tb.block - t.create_block, tb.is_buy=1) AS first_buy_offset
        FROM token_buyers tb
        INNER JOIN tokens t ON t.token_addr = tb.token_addr
        WHERE tb.buyer != t.dev_wallet
        GROUP BY tb.buyer, tb.token_addr
        HAVING first_buy_offset <= 5
          AND paid_bnb > 0
          AND recv_bnb > 0    -- only realized trades
    """)
    n_rows = c.query("SELECT count() FROM _wallet_token_pnl").result_rows[0][0]
    print(f"  {n_rows:,} (wallet, token) pairs with realized PnL ({time.time()-t0:.1f}s)")

    # Step 2 — aggregate per wallet
    print("[2/3] Aggregating per-wallet stats…")
    t1 = time.time()
    wallet_stats = c.query("""
        SELECT
            wallet,
            count() AS n_tokens,
            sum(paid_bnb) AS total_paid,
            sum(recv_bnb) AS total_recv,
            sum(recv_bnb) - sum(paid_bnb) AS pnl_bnb,
            countIf(recv_bnb > paid_bnb) AS wins,
            100.0 * countIf(recv_bnb > paid_bnb) / count() AS win_pct,
            avg(recv_bnb / paid_bnb - 1) * 100 AS avg_pct_return
        FROM _wallet_token_pnl
        GROUP BY wallet
        HAVING n_tokens >= 10
          AND total_paid >= 0.1   -- at least 0.1 BNB cumulative bought
    """).result_rows
    print(f"  {len(wallet_stats):,} wallets with ≥10 early-buy round-trips ({time.time()-t1:.1f}s)")

    # Step 3 — filter to "smart money": positive PnL, win > 40%
    smart = []
    for r in wallet_stats:
        wallet, n, paid, recv, pnl, wins, wp, apr = r
        if pnl > 0.5 and wp >= 40 and n >= 10:
            smart.append({
                "wallet": wallet, "n_tokens": n,
                "total_paid_bnb": round(paid, 3),
                "total_recv_bnb": round(recv, 3),
                "pnl_bnb": round(pnl, 3),
                "pnl_usd": round(pnl * 640, 0),
                "wins": wins, "win_pct": round(wp, 1),
                "avg_pct_return": round(apr, 1),
            })
    smart.sort(key=lambda r: -r["pnl_bnb"])
    print(f"\n[3/3] Smart-money wallets (pnl>0.5 BNB, win%>=40, n>=10): {len(smart):,}")

    # Compare with our curated KOL sets
    kol_clean = {r[0].lower() for r in c.query("SELECT wallet FROM _kol_clean").result_rows}
    curated = {r[0].lower() for r in c.query("SELECT wallet FROM _curated_kols").result_rows}

    smart_set = {r["wallet"] for r in smart}
    overlap_clean = len(smart_set & kol_clean)
    overlap_curated = len(smart_set & curated)
    print(f"  Smart-money set: {len(smart_set):,}")
    print(f"  Overlap with _kol_clean (132): {overlap_clean}")
    print(f"  Overlap with _curated_kols (207): {overlap_curated}")
    print(f"  NEW wallets (not in either): {len(smart_set - kol_clean - curated):,}")

    # Materialize as a CH table
    c.command("DROP TABLE IF EXISTS _smart_money")
    c.command("""
        CREATE TABLE _smart_money (
            wallet String, n_tokens UInt32, pnl_bnb Float64,
            win_pct Float32, avg_pct_return Float32
        ) ENGINE=MergeTree ORDER BY wallet
    """)
    rows_to_insert = [(s["wallet"], s["n_tokens"], s["pnl_bnb"],
                       s["win_pct"], s["avg_pct_return"]) for s in smart]
    if rows_to_insert:
        c.insert("_smart_money", rows_to_insert,
                 column_names=["wallet","n_tokens","pnl_bnb","win_pct","avg_pct_return"])
    print(f"  Materialized to lumina._smart_money ({len(rows_to_insert)} rows)")

    # CSV (top 200 for inspection)
    fields = ["rank","wallet","n_tokens","total_paid_bnb","total_recv_bnb",
              "pnl_bnb","pnl_usd","wins","win_pct","avg_pct_return"]
    with open(OUT_CSV, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for i, s in enumerate(smart, 1):
            s["rank"] = i
            w.writerow(s)
    print(f"\nCSV: {OUT_CSV}")

    # Markdown
    md = ["# Track 2: Smart-money universe discovery — 2026-05-14\n"]
    md.append(f"Filter: ≥10 realized round-trips on early-buy (block 0-5) tokens, "
              f"≥0.1 BNB cumulative paid, PnL > 0.5 BNB, win rate ≥ 40%.\n")
    md.append(f"## Headline counts\n")
    md.append(f"- Universe (≥10 round-trips total): **{len(wallet_stats):,}** wallets")
    md.append(f"- Smart-money (PnL>0.5 BNB, win≥40%): **{len(smart):,}** wallets")
    md.append(f"- Overlap with our 15 KOLs (named): unchecked")
    md.append(f"- Overlap with _kol_clean (132): **{overlap_clean}**")
    md.append(f"- Overlap with _curated_kols (207): **{overlap_curated}**")
    md.append(f"- **NEW wallets (not in either)**: **{len(smart_set - kol_clean - curated):,}**\n")
    md.append(f"This expands our 'tracked sniper' set from 132 to **{len(smart):,}** "
              f"({len(smart)/132:.0f}× larger). Drop-in replacement for Signal A in launchpad scorer.\n")

    md.append("## Top 30 smart-money wallets (by realized PnL)\n")
    md.append("| Rank | Wallet | n_tokens | PnL BNB | PnL USD | win % | avg % |")
    md.append("|---|---|---|---|---|---|---|")
    for s in smart[:30]:
        md.append(f"| {s['rank']} | `{s['wallet'][:14]}…` | {s['n_tokens']} | "
                  f"{s['pnl_bnb']:.2f} | ${s['pnl_usd']:,.0f} | "
                  f"{s['win_pct']:.1f}% | {s['avg_pct_return']:+.1f}% |")
    md.append("")

    # Distribution by PnL bucket
    md.append("## PnL distribution (BNB)\n")
    buckets = [(0.5, 1), (1, 5), (5, 10), (10, 50), (50, 100), (100, 1e9)]
    md.append("| Bucket | Wallets | Avg win % |")
    md.append("|---|---|---|")
    for lo, hi in buckets:
        in_b = [s for s in smart if lo <= s["pnl_bnb"] < hi]
        if not in_b: continue
        avg_wp = sum(s["win_pct"] for s in in_b) / len(in_b)
        md.append(f"| {lo}-{hi if hi < 1e8 else '∞'} BNB | {len(in_b)} | {avg_wp:.1f}% |")
    md.append("")

    OUT_MD.write_text("\n".join(md))
    print(f"MD:  {OUT_MD}")


if __name__ == "__main__":
    main()
