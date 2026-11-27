"""
score_devs.py — score every dev_wallet by their tokens' performance.

Method:
  Per token: dev = first non-PROXY-MANAGER actor on the token (the deployer).
  For each token, compute:
    - peak_mult = peak mcap / first non-dev-buy mcap
    - graduation: token's lifetime > N events (proxy)
    - rug: dev sold >50% of supply early
  Per dev:
    - n_tokens, n_avg_winners (peak >= 1.5x), n_rugs
    - avg_peak_mult, hit_rate

Output to lumina.dev_scores_v2.

Notes:
  Uses token_buyers (v1) for fourmeme + token_buyers_v2 for flap.
"""
import argparse
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from db import get_client


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--launchpad", default="all", choices=["all", "fourmeme", "flap"])
    ap.add_argument("--top-n", type=int, default=100)
    ap.add_argument("--min-tokens", type=int, default=10)
    ap.add_argument("--save", action="store_true")
    args = ap.parse_args()

    c = get_client()
    c.command("SET max_bytes_before_external_group_by = 1500000000")
    c.command("SET max_memory_usage = 12000000000")

    print(f"=== Dev scoring ({args.launchpad}) ===\n")

    # Source — combine both launchpads or one
    if args.launchpad == "fourmeme":
        src = "(SELECT 'fourmeme' AS launchpad, token_addr, buyer, block, log_index, is_buy, quote_in, tokens_out, tx_hash FROM lumina.token_buyers)"
    elif args.launchpad == "flap":
        src = "(SELECT launchpad, token_addr, buyer, block, log_index, is_buy, quote_in, tokens_out, tx_hash FROM lumina.token_buyers_v2 WHERE launchpad='flap')"
    else:
        src = """(
            SELECT 'fourmeme' AS launchpad, token_addr, buyer, block, log_index, is_buy, quote_in, tokens_out, tx_hash FROM lumina.token_buyers
            UNION ALL
            SELECT launchpad, token_addr, buyer, block, log_index, is_buy, quote_in, tokens_out, tx_hash FROM lumina.token_buyers_v2 WHERE launchpad='flap'
        )"""

    # For each token, identify the first buyer (the dev) and compute outcomes
    # using sum of buy quote_in (buy volume) which is a proxy for "did this token attract money"
    rows = c.query(f"""
        WITH per_token AS (
            SELECT
                launchpad,
                token_addr,
                argMin(buyer, block) AS dev,
                count() AS n_events,
                countDistinct(buyer) AS n_unique_buyers,
                sum(if(is_buy=1, toFloat64(quote_in)/1e18, 0)) AS bnb_in_total,
                sum(if(is_buy=0, toFloat64(quote_in)/1e18, 0)) AS bnb_out_total,
                max(block) - min(block) AS lifetime_blocks
            FROM {src}
            GROUP BY launchpad, token_addr
            HAVING n_events >= 5
        )
        SELECT
            dev,
            count() AS n_tokens,
            sum(if(n_unique_buyers >= 10, 1, 0)) AS n_attracted,
            sum(if(n_unique_buyers >= 20, 1, 0)) AS n_pumped,
            sum(if(n_unique_buyers >= 50, 1, 0)) AS n_big_pumped,
            round(avg(bnb_in_total), 3) AS avg_bnb_volume,
            round(sum(bnb_in_total), 3) AS total_bnb_volume,
            round(avg(toFloat64(n_unique_buyers)), 1) AS avg_buyers,
            round(avg(toFloat64(n_events)), 1) AS avg_events,
            round(toFloat64(sum(if(n_unique_buyers >= 20, 1, 0))) / count(), 4) AS pump_rate
        FROM per_token
        GROUP BY dev
        HAVING n_tokens >= {args.min_tokens}
        ORDER BY n_pumped DESC, total_bnb_volume DESC
        LIMIT {args.top_n}
    """).result_rows

    print(f"Top {len(rows)} devs by tokens-with-pump (≥20 unique buyers):\n")
    print(f"  {'rank':>4}  {'dev':<44}  {'tokens':>6}  {'attracted':>9}  {'pumped':>6}  {'big':>4}  {'avg_buy':>7}  {'pump%':>5}  {'tot_BNB':>10}")
    print("  " + "-"*125)
    for i, r in enumerate(rows[:args.top_n]):
        dev, n_tok, n_attr, n_pump, n_big, avg_v, tot_v, avg_b, avg_e, prate = r
        print(f"  {i+1:>4}  {dev:<44}  {n_tok:>6}  {n_attr:>9}  {n_pump:>6}  {n_big:>4}  {avg_b:>7.1f}  {prate*100:>4.1f}%  {tot_v:>+9.1f}")

    if args.save and rows:
        c.command("""
            CREATE TABLE IF NOT EXISTS lumina.dev_scores_v2 (
                rank UInt32, dev String,
                n_tokens UInt32, n_attracted UInt32, n_pumped UInt32, n_big_pumped UInt32,
                avg_bnb_volume Float32, total_bnb_volume Float64,
                avg_buyers Float32, avg_events Float32,
                pump_rate Float32,
                discovered_at DateTime DEFAULT now()
            ) ENGINE = ReplacingMergeTree(discovered_at) ORDER BY rank
        """)
        c.command("ALTER TABLE lumina.dev_scores_v2 DELETE WHERE 1=1")
        save_rows = []
        for i, r in enumerate(rows):
            dev, n_tok, n_attr, n_pump, n_big, avg_v, tot_v, avg_b, avg_e, prate = r
            save_rows.append((i+1, dev, int(n_tok), int(n_attr), int(n_pump), int(n_big),
                            float(avg_v), float(tot_v), float(avg_b), float(avg_e), float(prate)))
        c.insert("dev_scores_v2", save_rows, column_names=[
            "rank","dev","n_tokens","n_attracted","n_pumped","n_big_pumped",
            "avg_bnb_volume","total_bnb_volume","avg_buyers","avg_events","pump_rate"
        ])
        print(f"\nSaved {len(save_rows)} dev scores to lumina.dev_scores_v2")


if __name__ == "__main__":
    main()
