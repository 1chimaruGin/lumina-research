"""
backtest_dclone.py — KOL-D imitation backtest at retail gwei + retail size.

Differences from launchpad-snipe/backtest_v2.py:
  - Targets B_proven + C_active (NOT A_elite — D avoids it)
  - Tighter SL (D's discipline: -20% default vs V3's -30%)
  - Ladder exits: 33% at +30%, 33% at +60%, 34% at +120% (or trail)
  - Tight timeout: 200 blocks (~90s) — D's median hold is 50s
  - Lower gas (1 gwei = $0.36 RT, vs D's ~$32 RT)
  - Uses curated_kols_b10 as KOL_RUSH filter

Output: dclone-snipe/data/{label}.txt
"""
import argparse, os, sys, time
from collections import defaultdict
from pathlib import Path

# Reuse the BSC ClickHouse client from launchpad-snipe
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "launchpad-snipe" / "tools"))
from db import get_client

BNB_USD = 640.0
SIZE_BNB = 0.03
FEE = 0.01            # 1% per side (fourmeme)
GAS = 0.00056         # 1 gwei × 280k × 2 tx ≈ 0.00056 BNB ($0.36)
TOTAL_SUPPLY = 1_000_000_000


def slip(s, m): return min(0.5, s/(m/BNB_USD)) if m > 0 else 0.5


def pnl_partial(em, ex, sz):
    """PnL for a partial close. Gas is amortized — caller charges once."""
    if em <= 0 or ex is None: return 0
    si = slip(sz, em); so = slip(sz, ex); g = ex/em
    return (sz*g*(1-FEE-si)*(1-FEE-so) - sz) * BNB_USD


def mcap_from_event(quote_in, tokens_out, bnb_px=BNB_USD):
    if tokens_out == 0: return 0
    return (quote_in / tokens_out) * TOTAL_SUPPLY * bnb_px


def simulate_token(events, entry_block_offset, hold_blocks, sl_pct, tp_ladder,
                   trail_pct, trail_arm):
    """
    events: list of (block_offset, is_buy, quote_in, tokens_out)
    tp_ladder: list of (target_x, frac) — sells `frac` fraction at `target_x` × entry mcap
              e.g. [(1.30, 0.33), (1.60, 0.33), (2.20, 0.34)]
    """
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
    # Sort ladder ascending by target
    ladder = sorted(tp_ladder, key=lambda x: x[0])
    ladder_idx = 0  # next ladder rung
    legs_filled = []  # list of (mcap, frac) for partial sells

    exit_mcap = None
    reason = None
    remaining_frac = 1.0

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
            continue  # dust spike noise filter
        last_mcap = m
        if m > rmax: rmax = m

        # 1. SL — exit ALL remaining
        if m <= sl_thresh:
            exit_mcap = m
            reason = "sl"
            break
        # 2. TP ladder rungs
        while ladder_idx < len(ladder) and m >= em * ladder[ladder_idx][0]:
            target_x, frac_of_total = ladder[ladder_idx]
            sell_frac = min(frac_of_total, remaining_frac)
            if sell_frac > 0:
                legs_filled.append((em * target_x, sell_frac))
                remaining_frac -= sell_frac
            ladder_idx += 1
            if remaining_frac <= 0:
                exit_mcap = em * target_x
                reason = "tp_full_ladder"
                break
        if reason: break
        # 3. Trail (after peak ≥ trail_arm × entry)
        if rmax >= arm_thresh and m <= rmax * (1 - trail_pct):
            exit_mcap = m
            reason = "trail"
            break

    if exit_mcap is None:
        exit_mcap = last_mcap
        reason = "end"

    # Final close PnL across legs + remainder
    pnl_usd = 0.0
    for leg_mcap, leg_frac in legs_filled:
        pnl_usd += pnl_partial(em, leg_mcap, SIZE_BNB * leg_frac)
    if remaining_frac > 0:
        pnl_usd += pnl_partial(em, exit_mcap, SIZE_BNB * remaining_frac)
    # Charge gas (entry + final close + 1 per ladder leg if filled)
    n_tx_extra = len(legs_filled)  # ladder legs each cost 1 extra gas
    pnl_usd -= GAS * BNB_USD * (1 + n_tx_extra)

    # Determine "best" reason for stats: ladder if any legs filled
    if legs_filled and reason in ("end", "trail"):
        reason = f"{reason}+ladder({len(legs_filled)})"

    return pnl_usd, reason, em, exit_mcap


def parse_ladder(s):
    """e.g. '1.30:0.33,1.60:0.33,2.20:0.34' → [(1.30,0.33),...]"""
    return [tuple(float(x) for x in p.split(":")) for p in s.split(",")]


def main():
    global SIZE_BNB
    ap = argparse.ArgumentParser()
    ap.add_argument("--filter", default="tier IN ('B_proven','C_active')")
    ap.add_argument("--kol-rush-min", type=int, default=4,
                    help="curated_kols_b10 minimum (D's median winner: 6, loser: 2)")
    ap.add_argument("--entry-block", type=int, default=10)
    ap.add_argument("--hold-blocks", type=int, default=200)
    ap.add_argument("--sl", type=float, default=0.20)
    ap.add_argument("--tp-ladder", type=str, default="1.30:0.33,1.60:0.33,2.20:0.34")
    ap.add_argument("--trail", type=float, default=0.30)
    ap.add_argument("--trail-arm", type=float, default=2.0)
    ap.add_argument("--size", type=float, default=0.03)
    ap.add_argument("--label", default="dclone")
    args = ap.parse_args()
    SIZE_BNB = args.size

    ladder = parse_ladder(args.tp_ladder)
    full_filter = f"({args.filter}) AND curated_kols_b10 >= {args.kol_rush_min}"

    c = get_client()
    print(f"=== Backtest: {args.label} ===")
    print(f"  Pool filter:  {args.filter}")
    print(f"  KOL_RUSH min: {args.kol_rush_min} curated KOLs in first 10 blocks")
    print(f"  Entry block:  {args.entry_block}")
    print(f"  Exit: SL={args.sl*100:.0f}%, TP ladder={ladder}, trail={args.trail*100:.0f}% after {args.trail_arm}x peak, hold={args.hold_blocks}blk")
    print(f"  Size: {SIZE_BNB} BNB · gas ${GAS*BNB_USD:.2f}/RT (1 gwei)")
    print()

    print("Loading qualifying tokens…")
    tok_rows = c.query(f"SELECT token_addr FROM lumina.features_mig WHERE {full_filter}").result_rows
    tokens = [r[0] for r in tok_rows]
    print(f"  {len(tokens):,} qualifying tokens")
    if not tokens: return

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
                args.sl, ladder, args.trail, args.trail_arm
            )
            if p is None:
                by_reason[f"skip:{reason}"] += 1
                continue
            n_trades += 1
            if p > 0: n_wins += 1
            else: n_losses += 1
            pnl_total += p
            if ex_mcap >= em * 5: n_bigwin += 1
            by_reason[reason] += 1
            pnl_by_reason[reason] += p

        elapsed = time.time() - t0
        if (i // BATCH) % 5 == 0 and i > 0:
            print(f"  processed {i+BATCH}/{len(tokens)}  trades={n_trades}  pnl=${pnl_total:+,.0f}", flush=True)

    print()
    print(f"=== Results ===")
    print(f"  Trades:    {n_trades:,}")
    print(f"  Win rate:  {100*n_wins/max(1,n_trades):.1f}% ({n_wins}W / {n_losses}L)")
    print(f"  ≥5× wins:  {n_bigwin} ({100*n_bigwin/max(1,n_trades):.1f}%)")
    print(f"  Total PnL: ${pnl_total:+,.2f}")
    print(f"  PnL/trade: ${pnl_total/max(1,n_trades):+.2f}")
    print(f"  PnL/day (487d window): ${pnl_total/487:+.2f}")
    print()
    print(f"  Exit breakdown:")
    for reason, n in sorted(by_reason.items(), key=lambda x: -pnl_by_reason.get(x[0], 0)):
        if reason.startswith("skip:"): continue
        avg = pnl_by_reason[reason] / max(1, n)
        print(f"    {reason:<22} n={n:>5} avg=${avg:>+7.2f} total=${pnl_by_reason[reason]:>+9,.0f}")


if __name__ == "__main__":
    main()
