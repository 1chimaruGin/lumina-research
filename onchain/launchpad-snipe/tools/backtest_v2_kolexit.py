"""
backtest_v2_kolexit.py — backtest_v2 + KOL-sells exit experiment.

Adds an optional exit signal: if N+ unique CURATED KOLs (from kol_wallets.json)
SELL the token within a sliding W-block window, exit at that block's mcap.
Otherwise behaves identically to backtest_v2.

Goal: verify whether smart-money distribution detection adds PnL on top of V3.

Usage examples:
  # Baseline (V3 — no KOL-sells exit)
  python3 backtest_v2_kolexit.py --filter "tier='A_elite' OR curated_kols_b10>=8" \
      --entry-block 10 --hold-blocks 1000 --sl 0.30 --tp 5 --size 0.03 \
      --trail 0.99 --trail-arm 100 --kol-sells-min 0 --label V3_BASELINE

  # +KOL-sells exit (2 KOLs in 5 blocks)
  python3 backtest_v2_kolexit.py --filter "tier='A_elite' OR curated_kols_b10>=8" \
      --entry-block 10 --hold-blocks 1000 --sl 0.30 --tp 5 --size 0.03 \
      --trail 0.99 --trail-arm 100 --kol-sells-min 2 --kol-sells-window 5 \
      --label V3_PLUS_KOLEXIT
"""
import argparse, os, sys, time
from collections import defaultdict, deque
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from db import get_client

BNB_USD = 640.0
SIZE_BNB = 0.06
FEE = 0.01
GAS = 0.00058
TOTAL_SUPPLY = 1_000_000_000


def slip(s, m): return min(0.5, s/(m/BNB_USD)) if m > 0 else 0.5


def pnl(em, ex, sz):
    if em <= 0 or ex is None: return None
    si = slip(sz, em); so = slip(sz, ex); g = ex/em
    return (sz*g*(1-FEE-si)*(1-FEE-so) - sz - GAS) * BNB_USD


def mcap_from_event(quote_in, tokens_out, bnb_px=BNB_USD):
    if tokens_out == 0: return 0
    price_bnb = quote_in / tokens_out
    return price_bnb * TOTAL_SUPPLY * bnb_px


def simulate_token(events, entry_block_offset, hold_blocks, sl_pct, trail_pct, trail_arm, tp_x,
                   kol_sells_min, kol_sells_window):
    """
    events: list of (block_offset, is_buy, quote_in, tokens_out, kol_id) sorted by block.
            kol_id = curated KOL wallet (string) if buyer is in curated list AND is_buy==0,
                     else "" (empty). For buys, kol_id is also "" (we only track SELLS).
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
    exit_mcap = None
    reason = None
    sl_thresh = em * (1 - sl_pct)
    arm_thresh = em * trail_arm
    tp_thresh = em * tp_x

    # KOL-sells tracking: deque of (block_off, kol_id) within last kol_sells_window blocks
    kol_sells = deque()  # (block_off, kol_id)

    for blk_off, is_buy, qi, to, kol_id in events:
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

        # 1. SL
        if m <= sl_thresh:
            exit_mcap = m
            reason = "sl"
            break
        # 2. TP
        if m >= tp_thresh:
            exit_mcap = tp_thresh
            reason = "tp"
            break
        # 3. Trail
        if rmax >= arm_thresh and m <= rmax * (1 - trail_pct):
            exit_mcap = m
            reason = "trail"
            break
        # 4. KOL-sells exit (NEW)
        if kol_sells_min > 0 and (not is_buy) and kol_id:
            kol_sells.append((blk_off, kol_id))
            # Drop entries outside window
            while kol_sells and kol_sells[0][0] < blk_off - kol_sells_window:
                kol_sells.popleft()
            n_unique = len({k for _, k in kol_sells})
            if n_unique >= kol_sells_min:
                exit_mcap = m
                reason = "kol_exit"
                break

    if exit_mcap is None:
        exit_mcap = last_mcap
        reason = "end"
    return pnl(em, exit_mcap, SIZE_BNB), reason, em, exit_mcap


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
    ap.add_argument("--kol-sells-min", type=int, default=0,
                    help="Min unique curated KOL sells in window to exit. 0 = disabled.")
    ap.add_argument("--kol-sells-window", type=int, default=5,
                    help="Window in blocks to count unique KOL sells.")
    ap.add_argument("--label", default="kolexit")
    args = ap.parse_args()
    SIZE_BNB = args.size

    c = get_client()
    print(f"=== Backtest: {args.label} ===")
    print(f"  Filter: {args.filter}")
    print(f"  Entry: first event ≥ block_offset {args.entry_block}")
    print(f"  Exit: SL={args.sl*100:.0f}% TP={args.tp:.0f}× trail={args.trail*100:.0f}%@{args.trail_arm:.2f} hold={args.hold_blocks}blk")
    if args.kol_sells_min > 0:
        print(f"  +KOL-sells: ≥{args.kol_sells_min} unique curated KOLs sell within {args.kol_sells_window} blocks")
    print(f"  Size: {SIZE_BNB} BNB · gas ${GAS*640:.2f}")
    print()

    print("Loading qualifying tokens...")
    tok_rows = c.query(f"""
        SELECT token_addr FROM lumina.features_mig WHERE {args.filter}
    """).result_rows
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
    total_gross = 0.0
    by_reason = defaultdict(int)
    pnl_by_reason = defaultdict(float)
    sample_wins = []
    t0 = time.time()

    for i in range(0, len(tokens), BATCH):
        batch = tokens[i:i+BATCH]
        token_list = "','".join(batch)
        # Pull event with buyer + curated_kol flag
        rows = c.query(f"""
            SELECT b.token_addr, b.block, b.is_buy, b.quote_in, b.tokens_out, em.first_block,
                   if(ck.wallet IS NOT NULL AND b.is_buy = 0, b.buyer, '') AS kol_id
            FROM lumina.token_buyers b
            INNER JOIN lumina.token_early_metrics em ON b.token_addr = em.token_addr
            LEFT JOIN lumina._curated_kols ck ON b.buyer = ck.wallet
            WHERE b.token_addr IN ('{token_list}')
            ORDER BY b.token_addr, b.block, b.log_index
        """).result_rows

        per_token = defaultdict(list)
        for r in rows:
            tok, blk, is_buy, qi, to, first_blk, kol_id = r
            offset = blk - first_blk
            if offset > args.hold_blocks + 50:
                continue
            per_token[tok].append((offset, is_buy, int(qi), int(to), kol_id or ""))

        for tok, evs in per_token.items():
            evs.sort()
            p, reason, em, ex_mcap = simulate_token(
                evs, args.entry_block, args.hold_blocks,
                args.sl, args.trail, args.trail_arm, args.tp,
                args.kol_sells_min, args.kol_sells_window
            )
            if p is None:
                by_reason[f"skip:{reason}"] += 1
                continue
            n_trades += 1
            if p > 0: n_wins += 1
            else: n_losses += 1
            pnl_total += p
            gross = (ex_mcap/em - 1) * 100 if em > 0 else 0
            total_gross += gross
            if ex_mcap >= em * 5: n_mig += 1
            by_reason[reason] += 1
            pnl_by_reason[reason] += p
            if p > 50:
                sample_wins.append((tok, em, ex_mcap, p, reason))

        elapsed = time.time() - t0
        if (i // BATCH) % 5 == 0:
            print(f"  processed {i+BATCH}/{len(tokens)}  trades={n_trades}  pnl=${pnl_total:+,.0f}  rate={(i+BATCH)/max(elapsed,0.01):.0f} tok/s")

    print()
    print(f"=== Results ===")
    print(f"  Trades:    {n_trades:,}")
    print(f"  Win rate:  {100*n_wins/max(1,n_trades):.1f}% ({n_wins}W / {n_losses}L)")
    print(f"  ≥5× wins:  {n_mig} ({100*n_mig/max(1,n_trades):.1f}%)")
    print(f"  Avg gross: {total_gross/max(1,n_trades):.2f}%")
    print(f"  Total PnL: ${pnl_total:+,.2f}")
    print(f"  PnL/trade: ${pnl_total/max(1,n_trades):+.2f}")
    print()
    print(f"  Exit breakdown:")
    for reason, n in sorted(by_reason.items(), key=lambda x: -pnl_by_reason.get(x[0], 0)):
        if reason.startswith("skip:"): continue
        avg = pnl_by_reason[reason] / max(1, n)
        print(f"    {reason:<10} n={n:>5} avg=${avg:>+7.2f} total=${pnl_by_reason[reason]:>+9,.0f}")
    print()
    print(f"  Top winners (sample):")
    for tok, em, ex, p, r in sorted(sample_wins, key=lambda x: -x[3])[:10]:
        print(f"    {tok[:12]}  ${em:.0f}→${ex:.0f}  {ex/em:.2f}×  +${p:.2f}  ({r})")


if __name__ == "__main__":
    main()
