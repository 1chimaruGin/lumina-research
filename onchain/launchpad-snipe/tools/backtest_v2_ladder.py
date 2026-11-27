"""
backtest_v2_ladder.py — V3 baseline + PARTIAL PROFIT LADDER experiment.

Hypothesis: sell a fraction of position at intermediate target, hold rest to TP.
- Take partial at PARTIAL_X (e.g. 2×), sell PARTIAL_FRAC fraction
- Remaining position runs with same SL/TP/trail rules
- Total PnL = partial_pnl + remainder_pnl

This converts some "winner pumped then SL'd" cases into "partial locked in".
Trade-off: pure 5× runners give less (50% × 2× + 50% × 5× = 3.5× vs full 5×).
"""
import argparse, os, sys, time
from collections import defaultdict
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from db import get_client

BNB_USD = 640.0
SIZE_BNB = 0.06
FEE = 0.01
GAS = 0.00058
TOTAL_SUPPLY = 1_000_000_000


def slip(s, m): return min(0.5, s/(m/BNB_USD)) if m > 0 else 0.5


def pnl_partial(em, ex, sz_used):
    """PnL for a partial close. Gas amortized — only count once per token (caller decides)."""
    if em <= 0 or ex is None: return 0
    si = slip(sz_used, em); so = slip(sz_used, ex); g = ex/em
    return (sz_used*g*(1-FEE-si)*(1-FEE-so) - sz_used) * BNB_USD


def mcap_from_event(quote_in, tokens_out, bnb_px=BNB_USD):
    if tokens_out == 0: return 0
    price_bnb = quote_in / tokens_out
    return price_bnb * TOTAL_SUPPLY * bnb_px


def simulate_token(events, entry_block_offset, hold_blocks, sl_pct, trail_pct, trail_arm, tp_x,
                   partial_x, partial_frac):
    entry_event = None
    for ev in events:
        if ev[0] >= entry_block_offset:
            entry_event = ev
            break
    if entry_event is None:
        return None, "no_entry", 0, 0
    em = mcap_from_event(entry_event[2], entry_event[3])
    if em <= 0 or em < 500 or em > 50_000:
        return None, "bad_em", 0, 0

    rmax = em
    last_mcap = em
    sl_thresh = em * (1 - sl_pct)
    arm_thresh = em * trail_arm
    tp_thresh = em * tp_x
    partial_thresh = em * partial_x

    partial_taken = False
    partial_pnl = 0.0
    remaining_frac = 1.0  # fraction still held (1.0 = whole)
    sz_remaining = SIZE_BNB

    exit_mcap = None
    reason = None

    for blk_off, is_buy, qi, to in events:
        if blk_off <= entry_event[0]:
            continue
        if blk_off > entry_event[0] + hold_blocks:
            exit_mcap = last_mcap
            reason = "timeout"
            break
        m = mcap_from_event(qi, to)
        if m <= 0: continue
        if m > em * 50 and qi < 1e15:
            continue
        last_mcap = m
        if m > rmax: rmax = m

        # Partial take at PARTIAL_X (only once)
        if (not partial_taken) and partial_frac > 0 and m >= partial_thresh:
            sz_partial = SIZE_BNB * partial_frac
            partial_pnl += pnl_partial(em, m, sz_partial)
            partial_taken = True
            remaining_frac = 1.0 - partial_frac
            sz_remaining = SIZE_BNB * remaining_frac
            # Keep going — remainder still trades

        if m <= sl_thresh:
            exit_mcap = m; reason = "sl"; break
        if m >= tp_thresh:
            exit_mcap = tp_thresh; reason = "tp"; break
        if rmax >= arm_thresh and m <= rmax * (1 - trail_pct):
            exit_mcap = m; reason = "trail"; break

    if exit_mcap is None:
        exit_mcap = last_mcap
        reason = "end"

    # Compute PnL of remaining position
    if remaining_frac > 0:
        rem_pnl = pnl_partial(em, exit_mcap, sz_remaining)
    else:
        rem_pnl = 0

    total_pnl = partial_pnl + rem_pnl - GAS * BNB_USD  # gas charged once
    return total_pnl, reason, em, exit_mcap


def main():
    global SIZE_BNB
    ap = argparse.ArgumentParser()
    ap.add_argument("--filter", default="tier='A_elite' OR curated_kols_b10>=8")
    ap.add_argument("--entry-block", type=int, default=10)
    ap.add_argument("--hold-blocks", type=int, default=1000)
    ap.add_argument("--sl", type=float, default=0.30)
    ap.add_argument("--trail", type=float, default=0.99)
    ap.add_argument("--trail-arm", type=float, default=100.0)
    ap.add_argument("--tp", type=float, default=5.0)
    ap.add_argument("--size", type=float, default=0.03)
    ap.add_argument("--partial-x", type=float, default=2.0,
                    help="Take partial profit when mcap reaches this multiplier of entry.")
    ap.add_argument("--partial-frac", type=float, default=0.0,
                    help="Fraction of position to sell at partial-x. 0 = disabled (V3 baseline).")
    ap.add_argument("--label", default="ladder")
    args = ap.parse_args()
    SIZE_BNB = args.size

    c = get_client()
    print(f"=== Backtest: {args.label} ===")
    print(f"  Filter: {args.filter}")
    print(f"  Exit: SL={args.sl*100:.0f}% TP={args.tp:.0f}× hold={args.hold_blocks}blk")
    if args.partial_frac > 0:
        print(f"  +PARTIAL: sell {args.partial_frac*100:.0f}% at {args.partial_x:.1f}× entry")
    print(f"  Size: {SIZE_BNB} BNB")
    print()

    print("Loading qualifying tokens...")
    tok_rows = c.query(f"SELECT token_addr FROM lumina.features_mig WHERE {args.filter}").result_rows
    tokens = [r[0] for r in tok_rows]
    print(f"  {len(tokens):,} qualifying tokens")
    if not tokens:
        return

    print("Loading events...")
    BATCH = 5000
    pnl_total = 0.0
    n_trades = 0
    n_wins = 0
    n_losses = 0
    n_mig = 0
    by_reason = defaultdict(int)
    pnl_by_reason = defaultdict(float)
    t0 = time.time()

    for i in range(0, len(tokens), BATCH):
        batch = tokens[i:i+BATCH]
        token_list = "','".join(batch)
        rows = c.query(f"""
            SELECT b.token_addr, b.block, b.is_buy, b.quote_in, b.tokens_out, em.first_block
            FROM lumina.token_buyers b
            INNER JOIN lumina.token_early_metrics em ON b.token_addr = em.token_addr
            WHERE b.token_addr IN ('{token_list}')
            ORDER BY b.token_addr, b.block, b.log_index
        """).result_rows

        per_token = defaultdict(list)
        for r in rows:
            tok, blk, is_buy, qi, to, first_blk = r
            offset = blk - first_blk
            if offset > args.hold_blocks + 50: continue
            per_token[tok].append((offset, is_buy, int(qi), int(to)))

        for tok, evs in per_token.items():
            evs.sort()
            p, reason, em, ex_mcap = simulate_token(
                evs, args.entry_block, args.hold_blocks,
                args.sl, args.trail, args.trail_arm, args.tp,
                args.partial_x, args.partial_frac
            )
            if p is None:
                by_reason[f"skip:{reason}"] += 1; continue
            n_trades += 1
            if p > 0: n_wins += 1
            else: n_losses += 1
            pnl_total += p
            if ex_mcap >= em * 5: n_mig += 1
            by_reason[reason] += 1
            pnl_by_reason[reason] += p

        elapsed = time.time() - t0
        if (i // BATCH) % 5 == 0:
            print(f"  processed {i+BATCH}/{len(tokens)}  trades={n_trades}  pnl=${pnl_total:+,.0f}")

    print()
    print(f"=== Results ===")
    print(f"  Trades:    {n_trades:,}")
    print(f"  Win rate:  {100*n_wins/max(1,n_trades):.1f}%")
    print(f"  ≥5× wins:  {n_mig} ({100*n_mig/max(1,n_trades):.1f}%)")
    print(f"  Total PnL: ${pnl_total:+,.2f}")
    print(f"  PnL/trade: ${pnl_total/max(1,n_trades):+.2f}")
    print()
    print(f"  Exit breakdown:")
    for reason, n in sorted(by_reason.items(), key=lambda x: -pnl_by_reason.get(x[0], 0)):
        if reason.startswith("skip:"): continue
        avg = pnl_by_reason[reason] / max(1, n)
        print(f"    {reason:<10} n={n:>5} avg=${avg:>+7.2f} total=${pnl_by_reason[reason]:>+9,.0f}")


if __name__ == "__main__":
    main()
