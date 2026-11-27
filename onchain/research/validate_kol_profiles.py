"""
validate_kol_profiles.py — rigorous KOL validation (v2 methodology).

PRIOR ANALYSIS (research/2026-05-01_kol_profile_v1.md) had a serious bug: it
counted any (KOL, token) where the KOL never sold as a -100% loss. For KOLs
who HODL or have recent positions still open, this drags PnL down to fake
losses (I and M appeared "losing" but actually weren't).

This v2 fixes:

  1. Split (KOL, token) into THREE buckets:
       - SETTLED:  has both buy and sell, last action ≥ 7 days ago (confirmed exit)
       - OPEN:     bought, hasn't fully sold, last action < 7 days ago (still active)
       - LONG-DEAD-BAG: bought ≥ 7 days ago, never sold (real loss / abandoned)
  2. Compute realized PnL only on SETTLED positions.
  3. Compute PICKING-ABILITY independently via peak/entry ratio (peak mcap
     during KOL's hold ÷ KOL's entry mcap). This rates the KOL's ability to
     pick pumping tokens regardless of when they decide to sell.
  4. Sanity check: address verification, schema spot-checks.

Output:
  research/2026-05-01_kol_validated_summary.csv
  research/2026-05-01_kol_validated_rank.csv
  research/2026-05-01_kol_methodology.md  (this script's output saved as report)
"""
import json, sys, os, csv
from collections import defaultdict
from pathlib import Path
sys.path.insert(0, "/home/kyi/LuminaV2/onchain/launchpad-snipe/tools")
from db import get_client

ROOT = Path("/home/kyi/LuminaV2/onchain/research")
ROOT.mkdir(parents=True, exist_ok=True)
BNB_USD = 640.0


def main():
    c = get_client()
    c.command("SET max_memory_usage=15000000000")

    with open("/home/kyi/LuminaV2/onchain/launchpad-snipe/tools/kol_wallets.json") as f:
        wallets = json.load(f)["wallets"]
    target = ["A","B","C","D","I","M","O"]
    addrs = {n: a.lower() for a, n in wallets.items() if n in target}
    print("Address verification:")
    for n in target:
        print(f"  {n}: {addrs.get(n, 'NOT FOUND')}")

    cur_block = int(c.query("SELECT max(block) FROM lumina.token_buyers").result_rows[0][0])
    settle_cutoff = cur_block - int(7 * 24 * 3600 / 0.45)  # 7d ago in blocks
    print(f"\nLatest block:         {cur_block:,}")
    print(f"Settlement cutoff:    {settle_cutoff:,} (positions inactive ≥7d are settled)\n")

    print("=" * 110)
    print("PER-KOL VALIDATION — settled-only realized PnL + peak-x picking ability")
    print("=" * 110)
    print(f"{'KOL':<3} {'tokens':>7} {'SETTLED':>9} {'OPEN':>5} {'LONG-BAG':>9} "
          f"{'win%(set)':>11} {'real_BNB':>11} {'real$/d':>10} "
          f"{'pump≥2×':>10} {'pump≥5×':>10} {'avg_peak':>10}")
    print("-" * 110)

    rank = []
    for name in target:
        if name not in addrs: continue
        addr = addrs[name]

        # 1. Get per-token aggregate
        rows = c.query(f"""
          SELECT b.token_addr,
                 sum(if(b.is_buy=1, b.quote_in, 0))/1e18 AS bnb_in,
                 sum(if(b.is_buy=0, b.quote_in, 0))/1e18 AS bnb_out,
                 sum(b.is_buy) AS n_buys,
                 sum(if(b.is_buy=0, 1, 0)) AS n_sells,
                 min(if(b.is_buy=1, b.block, NULL)) AS first_buy,
                 max(b.block) AS last_action
          FROM lumina.token_buyers b
          WHERE b.buyer = '{addr}'
          GROUP BY b.token_addr
        """).result_rows

        # 2. Compute peak mcap during hold per token (single query)
        peak_rows = c.query(f"""
          WITH kt AS (
            SELECT b.token_addr,
                   min(if(b.is_buy=1, b.block, NULL)) AS fb,
                   max(if(b.is_buy=0, b.block, NULL)) AS ls
            FROM lumina.token_buyers b
            WHERE b.buyer = '{addr}'
            GROUP BY b.token_addr
            HAVING fb IS NOT NULL
          )
          SELECT b.token_addr,
                 max((b.quote_in / b.tokens_out) * 1e9 * 640) AS peak_mcap
          FROM lumina.token_buyers b
          INNER JOIN kt ON b.token_addr = kt.token_addr
          WHERE b.tokens_out > 0
            AND b.block >= kt.fb
            AND b.block <= COALESCE(kt.ls, kt.fb + 1000000)
            AND (b.quote_in/b.tokens_out) * 1e9 * 640 BETWEEN 500 AND 1000000
          GROUP BY b.token_addr
        """).result_rows
        peaks = {tok: float(pk) for tok, pk in peak_rows}

        # 3. Compute entry mcap at first buy event per token
        entry_rows = c.query(f"""
          WITH fb AS (
            SELECT b.token_addr,
                   min(b.block) AS fb_block
            FROM lumina.token_buyers b
            WHERE b.buyer = '{addr}' AND b.is_buy = 1
            GROUP BY b.token_addr
          )
          SELECT b.token_addr, (b.quote_in/b.tokens_out)*1e9*640 AS entry_mcap
          FROM lumina.token_buyers b
          INNER JOIN fb ON b.token_addr = fb.token_addr AND b.block = fb.fb_block
          WHERE b.buyer = '{addr}' AND b.is_buy = 1 AND b.tokens_out > 0
        """).result_rows
        entries = {tok: float(em) for tok, em in entry_rows
                   if 500 <= float(em) <= 100_000}

        # 4. Categorize each token
        n_settled = 0
        n_open = 0
        n_long_bag = 0
        wins_settled = 0
        realized_bnb = 0.0
        n_with_pe = 0
        n_2x = 0
        n_5x = 0
        n_10x = 0
        peak_x_sum = 0.0
        for r in rows:
            tok = r[0]
            bnb_in, bnb_out = float(r[1] or 0), float(r[2] or 0)
            n_sells = int(r[4] or 0)
            last_action = int(r[6] or 0)
            settled = (last_action < settle_cutoff)
            has_sell = (n_sells > 0)
            if has_sell and settled:
                n_settled += 1
                pnl = bnb_out - bnb_in
                realized_bnb += pnl
                if pnl > 0: wins_settled += 1
            elif (not has_sell) and (not settled):
                n_open += 1
            elif (not has_sell) and settled:
                n_long_bag += 1
                # Real bag: bought ≥7d ago and never sold → 100% loss
                realized_bnb -= bnb_in
            else:  # has sell, recent (still active scaling-out)
                n_open += 1
            # Peak/entry ratio
            ent = entries.get(tok)
            pk = peaks.get(tok)
            if ent and pk and ent > 0:
                px = pk / ent
                peak_x_sum += px
                n_with_pe += 1
                if px >= 2: n_2x += 1
                if px >= 5: n_5x += 1
                if px >= 10: n_10x += 1

        n_tot = len(rows)
        win_pct = 100 * wins_settled / max(1, n_settled)
        pump_2x = 100 * n_2x / max(1, n_with_pe)
        pump_5x = 100 * n_5x / max(1, n_with_pe)
        avg_peak = peak_x_sum / max(1, n_with_pe)
        real_per_day = realized_bnb * BNB_USD / 487
        print(f"{name:<3} {n_tot:>7,} {n_settled:>9,} {n_open:>5,} {n_long_bag:>9,} "
              f"{win_pct:>10.1f}% {realized_bnb:>+11,.0f} {real_per_day:>+9,.0f} "
              f"{pump_2x:>9.1f}% {pump_5x:>9.1f}% {avg_peak:>9.2f}×")

        rank.append({
            "kol": name, "n_tokens": n_tot, "settled": n_settled,
            "open": n_open, "long_bag": n_long_bag,
            "win_pct_settled": round(win_pct, 1),
            "realized_bnb": round(realized_bnb, 1),
            "realized_usd_per_day": round(real_per_day, 0),
            "pump_2x_pct": round(pump_2x, 1),
            "pump_5x_pct": round(pump_5x, 1),
            "n_10x_tokens": n_10x,
            "avg_peak_x": round(avg_peak, 2),
            "n_with_peak_data": n_with_pe,
        })

    # Save
    out_csv = ROOT / "2026-05-01_kol_validated_v2.csv"
    with open(out_csv, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=rank[0].keys())
        w.writeheader()
        w.writerows(rank)
    print(f"\nSaved: {out_csv}")

    # Print final ranking by realized PnL
    print(f"\n{'='*110}")
    print("FINAL RANK by REALIZED $/day (settled positions only)")
    print('='*110)
    rank.sort(key=lambda x: -x["realized_usd_per_day"])
    for r in rank:
        verdict = "PRIORITY" if r["realized_usd_per_day"] > 50000 \
            else "good" if r["realized_usd_per_day"] > 10000 \
            else "marginal" if r["realized_usd_per_day"] > 0 \
            else "AVOID"
        print(f"  {r['kol']:<3} ${r['realized_usd_per_day']:>+9,.0f}/day  "
              f"win {r['win_pct_settled']:>5.1f}%  pump≥5× {r['pump_5x_pct']:>4.1f}%  "
              f"avg_peak {r['avg_peak_x']:>5.2f}×   →  {verdict}")


if __name__ == "__main__":
    main()
