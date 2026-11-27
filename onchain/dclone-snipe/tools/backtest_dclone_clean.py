"""
backtest_dclone_clean.py — Re-run DCLONE_V1 with anti-spam filter.

Compares 4 universes:
  A) ORIGINAL:   tier IN ('B_proven','C_active') AND curated_kols_b10 >= 5
  B) NO_SPAMDEV: A but exclude dev_wallet IN _spam_devs (75 wallets devving 5+ tokens)
  C) CLEAN_KOL:  tier IN (...) AND curated_kols_b10_clean >= 5
                 (clean = drop the 75 fake-KOLs from KOL set, drop self-dev buys, drop <0.005 BNB dust)
  D) BOTH:       C ∩ NO_SPAMDEV

Reuses simulate_token() from backtest_dclone.py.
"""
import argparse, os, sys, time
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "launchpad-snipe" / "tools"))
from backtest_dclone import (
    BNB_USD, FEE, GAS, TOTAL_SUPPLY, SIZE_BNB,
    simulate_token, parse_ladder
)
import backtest_dclone as _bd
from db import get_client


UNIVERSES = {
    "A_ORIGINAL": """
        SELECT f.token_addr FROM features_mig f
        WHERE f.tier IN ('B_proven','C_active') AND f.curated_kols_b10 >= 5
    """,
    "B_NO_SPAMDEV": """
        SELECT f.token_addr FROM features_mig f
        INNER JOIN tokens t ON t.token_addr = f.token_addr
        WHERE f.tier IN ('B_proven','C_active') AND f.curated_kols_b10 >= 5
          AND t.dev_wallet NOT IN (SELECT dev_wallet FROM _spam_devs)
    """,
    "C_CLEAN_KOL": """
        SELECT f.token_addr FROM features_mig f
        INNER JOIN _kol_b10_clean c ON c.token_addr = f.token_addr
        WHERE f.tier IN ('B_proven','C_active') AND c.curated_kols_b10_clean >= 5
    """,
    "D_BOTH": """
        SELECT f.token_addr FROM features_mig f
        INNER JOIN tokens t ON t.token_addr = f.token_addr
        INNER JOIN _kol_b10_clean c ON c.token_addr = f.token_addr
        WHERE f.tier IN ('B_proven','C_active') AND c.curated_kols_b10_clean >= 5
          AND t.dev_wallet NOT IN (SELECT dev_wallet FROM _spam_devs)
    """,
}


def run_universe(c, label, sql, args, ladder, days_window):
    _bd.SIZE_BNB = args.size  # propagate to imported simulate_token

    rows = c.query(sql).result_rows
    tokens = [r[0] for r in rows]
    n_qual = len(tokens)
    print(f"\n=== Universe {label} ===")
    print(f"  Qualifying tokens: {n_qual:,}")
    if n_qual == 0:
        return {"label": label, "n_qual": 0, "n_trades": 0, "pnl_total": 0.0, "per_day": 0.0}

    BATCH = 5000
    pnl_total = 0.0
    n_trades = 0
    n_wins = 0
    n_losses = 0
    n_bigwin = 0
    by_reason = defaultdict(int)
    pnl_by_reason = defaultdict(float)
    t0 = time.time()

    for i in range(0, len(tokens), BATCH):
        batch = tokens[i:i+BATCH]
        token_list = "','".join(batch)
        rows = c.query(f"""
            SELECT b.token_addr, b.block, b.is_buy, b.quote_in, b.tokens_out, em.first_block
            FROM token_buyers b
            INNER JOIN token_early_metrics em ON b.token_addr = em.token_addr
            WHERE b.token_addr IN ('{token_list}')
            ORDER BY b.token_addr, b.block, b.log_index
        """).result_rows

        per_token = defaultdict(list)
        for r in rows:
            tok, blk, is_buy, qi, to, first_blk = r
            offset = blk - first_blk
            if offset > args.hold_blocks + 50:
                continue
            per_token[tok].append((offset, is_buy, int(qi), int(to)))

        for tok, evs in per_token.items():
            evs.sort()
            p, reason, em, ex_mcap = simulate_token(
                evs, args.entry_block, args.hold_blocks,
                args.sl, ladder, args.trail, args.trail_arm
            )
            if p is None:
                continue
            n_trades += 1
            if p > 0:
                n_wins += 1
            else:
                n_losses += 1
            pnl_total += p
            if ex_mcap >= em * 5:
                n_bigwin += 1
            by_reason[reason] += 1
            pnl_by_reason[reason] += p

    per_day = pnl_total / days_window
    print(f"  Trades:    {n_trades:,}")
    print(f"  Win rate:  {100*n_wins/max(1,n_trades):.1f}% ({n_wins}W/{n_losses}L)")
    print(f"  >=5x wins: {n_bigwin}")
    print(f"  Total PnL: ${pnl_total:+,.2f}")
    print(f"  $/trade:   ${pnl_total/max(1,n_trades):+.2f}")
    print(f"  $/day ({days_window}d): ${per_day:+.2f}")
    print(f"  Exit breakdown:")
    for reason, n in sorted(by_reason.items(), key=lambda x: -pnl_by_reason.get(x[0], 0)):
        avg = pnl_by_reason[reason] / max(1, n)
        print(f"    {reason:<22} n={n:>5} avg=${avg:>+7.2f} total=${pnl_by_reason[reason]:>+9,.0f}")
    return {
        "label": label, "n_qual": n_qual, "n_trades": n_trades,
        "n_wins": n_wins, "n_losses": n_losses, "n_bigwin": n_bigwin,
        "pnl_total": pnl_total, "per_day": per_day,
        "per_trade": pnl_total / max(1, n_trades),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--entry-block", type=int, default=10)
    ap.add_argument("--hold-blocks", type=int, default=100)
    ap.add_argument("--sl",          type=float, default=0.70)
    ap.add_argument("--tp-ladder",   default="10.0:1.00")
    ap.add_argument("--trail",       type=float, default=0.30)
    ap.add_argument("--trail-arm",   type=float, default=4.5)
    ap.add_argument("--size",        type=float, default=0.03)
    ap.add_argument("--days-window", type=int,   default=487)
    args = ap.parse_args()

    ladder = parse_ladder(args.tp_ladder)
    c = get_client()

    print("=== DCLONE_V1 Anti-Spam Backtest Comparison ===")
    print(f"  Exit policy: SL={args.sl*100:.0f}% TP_ladder={ladder} hold={args.hold_blocks}blk size={args.size}BNB")
    print(f"  Entry block: {args.entry_block}")

    results = []
    for label in ["A_ORIGINAL", "B_NO_SPAMDEV", "C_CLEAN_KOL", "D_BOTH"]:
        r = run_universe(c, label, UNIVERSES[label], args, ladder, args.days_window)
        results.append(r)

    print("\n=== Summary ===")
    print(f"{'Universe':<14}{'#tok':>8}{'trades':>9}{'$/trade':>10}{'$/day':>10}{'total':>14}{'big5x':>8}")
    for r in results:
        print(f"{r['label']:<14}{r['n_qual']:>8,}{r['n_trades']:>9,}"
              f"${r.get('per_trade',0):>+8.2f}${r['per_day']:>+8.2f}"
              f"${r['pnl_total']:>+12,.0f}{r.get('n_bigwin',0):>8}")

    a = next(r for r in results if r['label'] == 'A_ORIGINAL')
    d = next(r for r in results if r['label'] == 'D_BOTH')
    if a['per_day'] > 0:
        drop_pct = 100 * (1 - d['per_day'] / a['per_day'])
        print(f"\n  A -> D drop: {drop_pct:+.1f}% in $/day "
              f"(${a['per_day']:.0f} -> ${d['per_day']:.0f})")
    print(f"  A -> D universe shrink: {a['n_qual']:,} -> {d['n_qual']:,} tokens "
          f"({100*d['n_qual']/max(1,a['n_qual']):.1f}% remain)")


if __name__ == "__main__":
    main()
