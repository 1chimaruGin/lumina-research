"""
score_devs.py — rank BSC fourmeme devs by KOL-attract + profitability.

Foundation step 2 (after KOL validation).

For each dev wallet, compute:
  - n_tokens               total tokens launched
  - n_with_kol             tokens where any priority KOL bought
  - kol_attract_rate       n_with_kol / n_tokens
  - weighted_kol_score     sum across tokens of (1.0×D + 0.8×A + 0.7×B + 0.6×C + 0.3×O)
                            (binary per-KOL-per-token: did they buy?)
  - migration_rate         % graduated to PCS
  - target_pump_30         % of tokens whose peak ≥ +30% from creation mcap
  - target_pump_100        % whose peak ≥ +100% (i.e. 2×)
  - target_pump_500        % whose peak ≥ 5×
  - dump_factor            avg drawdown from peak by block 134 (~1min)
                            (lower = less rugpull tendency)
  - kol_speed_p50          median seconds from launch to first KOL buy
                            (faster = better signal for us to react)

Output: research/2026-05-01_dev_scores.csv
        research/2026-05-01_dev_scores_findings.md
"""
import json, sys, os, csv
from collections import defaultdict
from pathlib import Path
sys.path.insert(0, "/home/kyi/LuminaV2/onchain/launchpad-snipe/tools")
from db import get_client

ROOT = Path("/home/kyi/LuminaV2/onchain/research")
ROOT.mkdir(parents=True, exist_ok=True)

# Validated KOL signal weights from research/2026-05-01_kol_validated_findings.md
KOL_WEIGHTS = {
    "D": 1.0,   # 0x2ce9d43d1cba6ae31d7f07bfe0098dfa2d833373
    "A": 0.8,   # 0xbf004bff64725914ee36d03b87d6965b0ced4903
    "B": 0.7,   # 0xfe631cd3c9f7e879f936515265302677805f87b9
    "C": 0.6,   # 0x7a2363a401b2340c7941dd2eeff0196a5078d2e6
    "O": 0.3,   # 0x38e47fece3ea323e864c65410f6458c820eaa897
    # I and M are excluded (negative signal on BSC)
}


def main():
    c = get_client()
    c.command("SET max_memory_usage=15000000000")
    c.command("SET max_bytes_before_external_group_by=2000000000")

    # Load KOL addresses
    with open("/home/kyi/LuminaV2/onchain/launchpad-snipe/tools/kol_wallets.json") as f:
        wallets = json.load(f)["wallets"]
    name_to_addr = {n: a.lower() for a, n in wallets.items() if n in KOL_WEIGHTS}
    print("Priority KOL signal weights:")
    for n in sorted(KOL_WEIGHTS, key=lambda x: -KOL_WEIGHTS[x]):
        print(f"  {n}: weight={KOL_WEIGHTS[n]:.1f}  addr={name_to_addr.get(n)}")
    print()

    # Step 1: per-token aggregate facts (event-level)
    # We need: launch_block, dev, migrated, peak_mcap_first_60s, peak_mcap_first_30min,
    #           which priority KOLs bought
    # For tractability: process via materialized temp tables.

    print("Building per-token peak metrics (single-pass aggregation)...")
    c.command("DROP TABLE IF EXISTS lumina._dev_score_peaks")
    c.command("""
      CREATE TABLE lumina._dev_score_peaks ENGINE=MergeTree ORDER BY token_addr AS
      SELECT
        b.token_addr,
        max(if(b.block - ts.first_block <= 134,
               (b.quote_in/b.tokens_out)*1e9*640, 0)) AS peak_60s,
        max(if(b.block - ts.first_block <= 4000,
               (b.quote_in/b.tokens_out)*1e9*640, 0)) AS peak_30min
      FROM lumina.token_buyers b
      INNER JOIN lumina.token_summary ts ON b.token_addr = ts.token_addr
      WHERE ts.launchpad = 'fourmeme'
        AND b.tokens_out > 0
        AND b.block - ts.first_block BETWEEN 0 AND 4000
        AND (b.quote_in/b.tokens_out)*1e9*640 BETWEEN 500 AND 100000
      GROUP BY b.token_addr
    """)
    print(f"  peaks computed")

    print("Building per-token launch metrics...")
    c.command("DROP TABLE IF EXISTS lumina._dev_score_tokens")
    c.command("""
      CREATE TABLE lumina._dev_score_tokens ENGINE=MergeTree ORDER BY token_addr AS
      SELECT
        ts.token_addr,
        ts.dev_wallet,
        ts.first_block AS launch_block,
        ts.migrated,
        ifNull(p.peak_60s, 0)   AS peak_60s,
        ifNull(p.peak_30min, 0) AS peak_30min
      FROM lumina.token_summary ts
      LEFT JOIN lumina._dev_score_peaks p ON ts.token_addr = p.token_addr
      WHERE ts.launchpad = 'fourmeme'
    """)
    n_tokens = c.query("SELECT count(*) FROM lumina._dev_score_tokens").result_rows[0][0]
    print(f"  {n_tokens:,} tokens scored")

    # Step 2: pull entry mcap (first non-dev buy) per token. Use min(block, log_index)
    # to dedupe cases where multiple buys land in the same block.
    print("Pulling entry mcap per token...")
    c.command("DROP TABLE IF EXISTS lumina._dev_score_entry")
    c.command("""
      CREATE TABLE lumina._dev_score_entry ENGINE=MergeTree ORDER BY token_addr AS
      SELECT
        token_addr,
        avgIf(entry_mcap, rn = 1) AS entry_mcap
      FROM (
        SELECT
          b.token_addr,
          (b.quote_in/b.tokens_out)*1e9*640 AS entry_mcap,
          row_number() OVER (PARTITION BY b.token_addr ORDER BY b.block, b.log_index) AS rn
        FROM lumina.token_buyers b
        INNER JOIN lumina.token_summary ts ON b.token_addr = ts.token_addr
        WHERE b.is_buy = 1 AND b.buyer != ts.dev_wallet AND b.tokens_out > 0
      )
      GROUP BY token_addr
      HAVING entry_mcap BETWEEN 500 AND 50000
    """)
    n_e = c.query("SELECT count(*), count(DISTINCT token_addr) FROM lumina._dev_score_entry").result_rows[0]
    print(f"  entry table: {n_e[0]:,} rows / {n_e[1]:,} unique tokens (must be equal)")

    # Step 3: per-token, which priority KOLs bought (within first 134 blocks)
    print("Computing per-token KOL-attract...")
    c.command("DROP TABLE IF EXISTS lumina._dev_score_kols")
    weights_sql = ",\n        ".join(
        f"sum(if(b.buyer = '{addr}' AND b.is_buy = 1, 1, 0)) AS bought_{name}"
        for name, addr in name_to_addr.items()
    )
    c.command(f"""
      CREATE TABLE lumina._dev_score_kols ENGINE=MergeTree ORDER BY token_addr AS
      SELECT
        b.token_addr,
        {weights_sql},
        min(if(b.buyer IN ('{"','".join(name_to_addr.values())}') AND b.is_buy=1,
               b.block - ts.first_block, NULL)) AS first_kol_block
      FROM lumina.token_buyers b
      INNER JOIN lumina.token_summary ts ON b.token_addr = ts.token_addr
      WHERE b.is_buy = 1
        AND b.block BETWEEN ts.first_block AND ts.first_block + 134
      GROUP BY b.token_addr
    """)

    # Step 4: aggregate per dev
    print("Aggregating per dev...")
    weighted_sum = " + ".join(
        f"if(k.bought_{name} > 0, {w}, 0)" for name, w in KOL_WEIGHTS.items()
    )
    any_kol = " OR ".join(f"k.bought_{name} > 0" for name in KOL_WEIGHTS)
    rows = c.query(f"""
      SELECT
        t.dev_wallet,
        count(DISTINCT t.token_addr) AS n_tokens,
        sum(if({any_kol}, 1, 0)) AS n_with_any_kol,
        sum({weighted_sum}) AS weighted_kol_score,
        sum(t.migrated) AS n_migrated,
        sum(if(t.peak_60s >= e.entry_mcap * 1.3, 1, 0)) AS n_pump30_60s,
        sum(if(t.peak_60s >= e.entry_mcap * 2.0, 1, 0)) AS n_pump100_60s,
        sum(if(t.peak_60s >= e.entry_mcap * 5.0, 1, 0)) AS n_pump500_60s,
        sum(if(t.peak_30min >= e.entry_mcap * 2.0, 1, 0)) AS n_pump100_30min,
        sum(if(t.peak_30min >= e.entry_mcap * 5.0, 1, 0)) AS n_pump500_30min,
        avg(if(e.entry_mcap > 0, t.peak_60s / e.entry_mcap, 0)) AS avg_peak_x_60s,
        avg(k.first_kol_block) AS avg_first_kol_block,
        sum(if(k.bought_D > 0, 1, 0)) AS n_with_D,
        sum(if(k.bought_A > 0, 1, 0)) AS n_with_A,
        sum(if(k.bought_B > 0, 1, 0)) AS n_with_B,
        sum(if(k.bought_C > 0, 1, 0)) AS n_with_C,
        sum(if(k.bought_O > 0, 1, 0)) AS n_with_O
      FROM lumina._dev_score_tokens t
      LEFT JOIN lumina._dev_score_entry e ON t.token_addr = e.token_addr
      LEFT JOIN lumina._dev_score_kols  k ON t.token_addr = k.token_addr
      WHERE e.entry_mcap > 0
      GROUP BY t.dev_wallet
      HAVING n_tokens >= 5  -- need at least 5 tokens for meaningful stats
    """).result_rows
    print(f"  {len(rows):,} devs with ≥5 tokens")

    # Score and rank
    devs = []
    for r in rows:
        (dev, n_tokens, n_with_any_kol, weighted_score, n_mig,
         n_pump30, n_pump100, n_pump500, n_pump100_30m, n_pump500_30m,
         avg_peak_x, avg_first_kol_block,
         n_D, n_A, n_B, n_C, n_O) = r
        devs.append({
            "dev_wallet": dev,
            "n_tokens": int(n_tokens),
            "n_with_any_kol": int(n_with_any_kol),
            "kol_attract_rate": round(n_with_any_kol / max(1, n_tokens), 4),
            "weighted_kol_score": round(float(weighted_score), 2),
            "weighted_per_token": round(float(weighted_score) / max(1, n_tokens), 4),
            "n_migrated": int(n_mig),
            "migration_rate": round(int(n_mig) / max(1, n_tokens), 4),
            "n_pump30_60s": int(n_pump30),
            "pump30_rate_60s": round(int(n_pump30) / max(1, n_tokens), 4),
            "n_pump100_60s": int(n_pump100),
            "pump100_rate_60s": round(int(n_pump100) / max(1, n_tokens), 4),
            "n_pump500_60s": int(n_pump500),
            "n_pump500_30min": int(n_pump500_30m),
            "avg_peak_x_60s": round(float(avg_peak_x or 0), 3),
            "avg_first_kol_block": round(float(avg_first_kol_block or 0), 1),
            "n_with_D": int(n_D),
            "n_with_A": int(n_A),
            "n_with_B": int(n_B),
            "n_with_C": int(n_C),
            "n_with_O": int(n_O),
        })

    # Composite "watchability" score:
    #   weighted_per_token   ← KOL-attract (signal quality)
    # × pump100_rate_60s     ← actually pumps fast (matters for us)
    # × log(n_tokens)        ← reliability (more samples = more confidence)
    import math
    for d in devs:
        d["composite_score"] = round(
            d["weighted_per_token"] * d["pump100_rate_60s"] *
            math.log(1 + d["n_tokens"]),
            5
        )

    devs.sort(key=lambda x: -x["composite_score"])

    # Write CSV
    out_csv = ROOT / "2026-05-01_dev_scores.csv"
    with open(out_csv, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(devs[0].keys()))
        w.writeheader()
        w.writerows(devs)
    print(f"\nWrote {out_csv} ({len(devs):,} devs)")

    # Print top 30 + bottom 5 + cohort summary
    print(f"\n{'='*120}")
    print(f"TOP 30 DEVS BY COMPOSITE SCORE")
    print('='*120)
    print(f"{'rank':>4} {'dev':<14} {'n_tok':>6} {'kol%':>6} "
          f"{'D':>4} {'A':>4} {'B':>4} {'C':>4} {'O':>4} "
          f"{'mig%':>6} {'pump30%':>8} {'pump100%':>9} {'avg_peak':>9} "
          f"{'kol_blk':>8} {'composite':>10}")
    for i, d in enumerate(devs[:30], 1):
        print(f"{i:>4} {d['dev_wallet'][:12]:<14} {d['n_tokens']:>6} "
              f"{100*d['kol_attract_rate']:>5.1f}% "
              f"{d['n_with_D']:>4} {d['n_with_A']:>4} {d['n_with_B']:>4} "
              f"{d['n_with_C']:>4} {d['n_with_O']:>4} "
              f"{100*d['migration_rate']:>5.1f}% "
              f"{100*d['pump30_rate_60s']:>7.1f}% {100*d['pump100_rate_60s']:>8.1f}% "
              f"{d['avg_peak_x_60s']:>8.2f}x "
              f"{d['avg_first_kol_block']:>7.1f} {d['composite_score']:>10.5f}")

    # Cohort: top-10 vs avg
    top10 = devs[:10]
    if len(devs) > 50:
        avg_50_to_500 = devs[50:500] if len(devs) >= 500 else devs[50:]
    else:
        avg_50_to_500 = devs[len(top10):]

    def avgf(xs, k): return sum(x[k] for x in xs) / max(1, len(xs))

    print(f"\n=== Cohort comparison ===")
    print(f"{'metric':<30} {'top-10 avg':>15} {'mid-tier avg':>15}")
    for k in ["n_tokens", "kol_attract_rate", "weighted_per_token",
              "migration_rate", "pump30_rate_60s", "pump100_rate_60s", "avg_peak_x_60s"]:
        v1 = avgf(top10, k); v2 = avgf(avg_50_to_500, k)
        if k.endswith("_rate") or k.endswith("_rate_60s") or k == "kol_attract_rate":
            print(f"  {k:<30} {100*v1:>13.2f}% {100*v2:>13.2f}%")
        elif "peak" in k:
            print(f"  {k:<30} {v1:>14.2f}x {v2:>14.2f}x")
        else:
            print(f"  {k:<30} {v1:>15.3f} {v2:>15.3f}")

    # Cleanup temp tables
    print()
    for t in ["_dev_score_tokens", "_dev_score_entry", "_dev_score_kols", "_dev_score_peaks"]:
        c.command(f"DROP TABLE IF EXISTS lumina.{t}")
    print(f"Cleaned up temp tables.")


if __name__ == "__main__":
    main()
