"""
discover_kols.py — score every wallet on its memecoin trading ROI to discover
new candidate KOLs beyond the 14 hand-curated ones.

Method:
  1. For each (wallet, token), compute net BNB = sum(sells.quote) - sum(buys.quote)
  2. Aggregate per wallet: total_pnl_bnb, n_tokens, n_winners (pnl > 0)
  3. Filter:
       - min_tokens (≥10 trades to dampen luck)
       - min_pnl_bnb (positive ROI threshold)
       - min_hit_rate (% of tokens with positive PnL)
  4. Rank by total_pnl_bnb / n_tokens (avg PnL per trade)

Outputs to lumina.discovered_kols and prints top N.

Note: this is "realized PnL" — only counting closed positions (sold).
Open positions (still holding tokens) are excluded. Conservative.
"""
import argparse
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from db import get_client


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--launchpad", default="fourmeme",
                    help="fourmeme/flap/grafun. Uses token_buyers (legacy) if fourmeme + no v2 data.")
    ap.add_argument("--min-tokens", type=int, default=10,
                    help="min unique tokens traded by a wallet (default 10)")
    ap.add_argument("--min-pnl-bnb", type=float, default=0.5,
                    help="min total realized BNB PnL across all tokens (default 0.5 BNB)")
    ap.add_argument("--min-hit-rate", type=float, default=0.30,
                    help="min fraction of tokens with positive PnL (default 0.30)")
    ap.add_argument("--top-n", type=int, default=100)
    ap.add_argument("--save", action="store_true",
                    help="Persist top-N to lumina.discovered_kols")
    args = ap.parse_args()

    c = get_client()

    # fourmeme lives in v1 table (token_buyers), other launchpads in v2.
    if args.launchpad == "fourmeme":
        v1_rows = c.query("SELECT count() FROM lumina.token_buyers").result_rows[0][0]
        v2_rows = c.query("SELECT count() FROM lumina.token_buyers_v2 WHERE launchpad='fourmeme'").result_rows[0][0]
        if v1_rows >= v2_rows:
            src = "lumina.token_buyers"
        else:
            src = "(SELECT * FROM lumina.token_buyers_v2 WHERE launchpad = 'fourmeme')"
    else:
        src = f"(SELECT * FROM lumina.token_buyers_v2 WHERE launchpad = '{args.launchpad}')"

    # 1. Per-(wallet, token) realized PnL in BNB
    # quote_in is uint256 wei; divide by 1e18 to get BNB. Buy = negative cashflow,
    # sell = positive cashflow. Realized PnL = sum sells - sum buys IF wallet sold.
    print(f"=== KOL discovery from {src} ===\n")
    print("Computing per-wallet aggregates...")

    # Allow external group-by (spill to disk) for large datasets
    c.command("SET max_bytes_before_external_group_by = 1000000000")
    c.command("SET max_memory_usage = 10000000000")
    # Sanity filter: drop events with impossibly large quote_in (parsing
    # artifacts in early blocks where decimals/format differed). Cap at 10K BNB
    # per-event — generous, real KOL trades are <500 BNB.
    rows = c.query(f"""
        WITH per_pos AS (
            SELECT
                buyer,
                token_addr,
                sum(if(is_buy = 1 AND toFloat64(quote_in) < 1e22, toFloat64(quote_in) / 1e18, 0)) AS bnb_in,
                sum(if(is_buy = 0 AND toFloat64(quote_in) < 1e22, toFloat64(quote_in) / 1e18, 0)) AS bnb_out,
                count() AS events,
                sum(if(is_buy = 1, 1, 0)) AS buys,
                sum(if(is_buy = 0, 1, 0)) AS sells
            FROM {src}
            GROUP BY buyer, token_addr
        )
        SELECT
            buyer,
            count() AS n_tokens,
            sum(if(sells > 0, 1, 0)) AS n_closed,
            sum(if(sells > 0 AND (bnb_out - bnb_in) > 0, 1, 0)) AS n_winners,
            round(sum(if(sells > 0, bnb_out - bnb_in, 0)), 4) AS total_pnl_bnb,
            round(sum(if(sells > 0, bnb_out - bnb_in, 0)) / nullIf(sum(if(sells > 0, 1, 0)), 0), 6) AS avg_pnl_bnb,
            round(toFloat64(sum(if(sells > 0 AND (bnb_out - bnb_in) > 0, 1, 0))) / nullIf(toFloat64(sum(if(sells > 0, 1, 0))), 0), 4) AS hit_rate
        FROM per_pos
        GROUP BY buyer
        HAVING n_closed >= {args.min_tokens}
            AND total_pnl_bnb >= {args.min_pnl_bnb}
            AND hit_rate >= {args.min_hit_rate}
        ORDER BY total_pnl_bnb DESC
        LIMIT {args.top_n}
    """).result_rows

    print(f"Found {len(rows)} wallets passing filters:")
    print(f"  min_tokens >= {args.min_tokens}")
    print(f"  min_pnl_bnb >= {args.min_pnl_bnb}")
    print(f"  min_hit_rate >= {args.min_hit_rate}")
    print()
    print(f"  {'rank':>4}  {'wallet':<44}  {'tokens':>6}  {'closed':>6}  {'wins':>5}  {'win%':>5}  {'total BNB':>12}  {'avg BNB':>10}")
    print("  " + "-"*120)

    # Match against existing KOL_WALLETS
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    try:
        from live_paper_trade import KOL_WALLETS
    except Exception:
        KOL_WALLETS = {}

    for i, r in enumerate(rows[:args.top_n]):
        buyer, n_tokens, n_closed, n_winners, total_bnb, avg_bnb, hit = r
        marker = ""
        if buyer.lower() in KOL_WALLETS:
            marker = f"  ← KOL {KOL_WALLETS[buyer.lower()]}"
        print(f"  {i+1:>4}  {buyer:<44}  {n_tokens:>6}  {n_closed:>6}  {n_winners:>5}  "
              f"{hit*100:>4.0f}%  {total_bnb:>+11.3f}  {avg_bnb:>+9.4f}{marker}")

    if args.save and rows:
        c.command("""
            CREATE TABLE IF NOT EXISTS lumina.discovered_kols (
                rank UInt32, wallet String,
                n_tokens UInt32, n_closed UInt32, n_winners UInt32,
                hit_rate Float32, total_pnl_bnb Float64, avg_pnl_bnb Float64,
                discovered_at DateTime DEFAULT now()
            ) ENGINE = ReplacingMergeTree(discovered_at) ORDER BY rank
        """)
        c.command("ALTER TABLE lumina.discovered_kols DELETE WHERE 1=1")
        save_rows = [(i+1, r[0], r[1], r[2], r[3], r[6], r[4], r[5]) for i, r in enumerate(rows)]
        c.insert("discovered_kols", save_rows, column_names=[
            "rank", "wallet", "n_tokens", "n_closed", "n_winners",
            "hit_rate", "total_pnl_bnb", "avg_pnl_bnb"
        ])
        print(f"\nSaved {len(save_rows)} discovered KOLs to lumina.discovered_kols")


if __name__ == "__main__":
    main()
