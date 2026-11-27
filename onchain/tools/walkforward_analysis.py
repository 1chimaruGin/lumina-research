#!/usr/bin/env python3
"""
walkforward_analysis.py — Walk-forward backtest for the dev-snipe strategy.

Structure (no data leakage):
  Train week N  → discover top devs using 30d rolling window ending Week N
  Test  week N+1 → evaluate THOSE devs on the NEXT week's tokens

Full P&L model:
  ├── Trading fee:   1% buy + 1% sell per sell tx  (multiple sells on ladder)
  ├── Gas cost:      buy_gwei × gas_limit_buy + N_sells × sell_gwei × gas_limit_sell
  ├── Exit strategy: progressive ladder from config.yaml
  │     20% at +50%, 20% at +100%, 5% per +50% continuation
  │     trailing stop 30% below peak (after level 2), hard SL -40%
  │     max_hold_sec = 90s → force-exit remaining at ~120s price (approx)
  └── Dump case:     exit at 120s price (final_mcap_bnb from dump_prices.csv)

Execution uncertainty:
  We may not be the FIRST buyer after TOKEN_CREATE. Models three entry scenarios:
    ideal    — we buy at entry_mcap_bnb (first buyer, optimistic)
    +10%     — we buy at entry_mcap × 1.10 (1 block late, ~3s delay)
    +20%     — we buy at entry_mcap × 1.20 (2 blocks late)

KOL arrival filter (max_ms_after_create):
  We only take a trade if KOL arrives within N seconds of token creation.
  (From config: 10s default, but we test 10, 30, 60, 120s for sensitivity)

Usage:
  python3 tools/walkforward_analysis.py --train-week 2026-W14 --test-week 2026-W15
  python3 tools/walkforward_analysis.py --train-week 2026-W15 --test-week 2026-W16
  python3 tools/walkforward_analysis.py --train-week 2026-W14 --test-week 2026-W15 \\
      --trade-bnb 0.1 --buy-gwei 12 --kol-window 30
"""

import argparse
import csv
import os
import sys
from pathlib import Path

# ── Exit strategy (from config.yaml) ─────────────────────────────────────────
# Progressive ladder
LADDER_LEVELS = [
    (0.50,  0.20),   # +50%:  sell 20%
    (1.00,  0.20),   # +100%: sell 20%
]
CONTINUATION_STEP = 0.50  # additional TP every +50% after level 2
CONTINUATION_PCT  = 0.05  # sell 5% of original at each continuation
HARD_SL           = -0.40  # -40% hard stop loss
TRAIL_PCT         = 0.30   # trailing stop: 30% below peak (armed after level 2)
GAS_SELL_GWEI     = 5      # sell gas gwei (from config)
GAS_SELL_LIMIT    = 150_000  # sell gas limit (from config)
GAS_BUY_LIMIT     = 300_000  # buy gas limit (estimated)
FOUR_MEME_FEE     = 0.01   # 1% per transaction side

# ── Helpers ───────────────────────────────────────────────────────────────────

def safe_float(v, default=None):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default

def read_csv(path: str) -> list[dict]:
    with open(path, newline="") as f:
        return list(csv.DictReader(f))

def ladder_exit(peak_mult: float, trail_floor_mult: float,
                trade_bnb: float, entry_mult: float = 1.0) -> tuple[float, float, int]:
    """
    Simulate progressive ladder exit given a peak multiple.
    entry_mult: entry price as multiple of reference (1.0 = ideal, 1.1 = 10% late etc.)
    Returns: (gross_bnb_received, n_sell_txs, remaining_fraction_at_exit)

    gross_bnb_received: total BNB received from all sells (before fees)
    n_sell_txs: number of sell transactions (for gas calculation)
    """
    # Adjust peak_mult relative to our actual entry (if we entered late)
    # If we entered at entry_mult × entry_mcap, and peak is peak_mult × entry_mcap,
    # then our effective peak from OUR entry = peak_mult / entry_mult
    effective_peak = peak_mult / entry_mult

    # Hard SL: if effective_peak ever goes below HARD_SL... but we only have peak, not path.
    # If effective_peak < 0 (price went below entry), treat as SL exit.
    if effective_peak <= (1 + HARD_SL):
        # SL triggered — exit 100% at SL price (or at final price if smaller)
        exit_price = max(1 + HARD_SL, effective_peak)
        gross = trade_bnb * exit_price
        return gross, 1, 0.0

    remaining = 1.0      # fraction of original position still held
    gross     = 0.0      # total gross BNB received
    n_sells   = 0

    # Level 1 and 2 ladder
    for trigger_frac, sell_frac in LADDER_LEVELS:
        trigger_mult = 1 + trigger_frac
        if effective_peak >= trigger_mult:
            sold_frac = min(sell_frac, remaining)
            gross    += trade_bnb * sold_frac * trigger_mult
            remaining -= sold_frac
            n_sells  += 1

    # Continuation sells (every +50% above level 2)
    level = 2.0  # starts above +100% → 2.0x
    while effective_peak >= level + CONTINUATION_STEP and remaining > 0.001:
        level += CONTINUATION_STEP
        sold_frac = min(CONTINUATION_PCT, remaining)
        gross    += trade_bnb * sold_frac * level
        remaining -= sold_frac
        n_sells  += 1

    # Trailing stop exit: trailing stop at 30% below peak (armed after level 2)
    # We approximate the trailing exit price as peak × (1 - TRAIL_PCT)
    # Also capped by our approximated 90s force-exit (we use trail as the floor)
    if remaining > 0.001:
        trail_exit_mult = max(effective_peak * (1 - TRAIL_PCT), trail_floor_mult / entry_mult)
        gross += trade_bnb * remaining * trail_exit_mult
        n_sells += 1
        remaining = 0.0

    return gross, n_sells, remaining


def compute_pnl(gross_received: float, n_sell_txs: int,
                trade_bnb: float, buy_gwei: float) -> float:
    """
    Net P&L in BNB after:
      - buy fee (1% of trade_bnb)
      - sell fees (1% per sell tx on proceeds)
      - buy gas cost
      - sell gas costs
    """
    fee_sell_total   = gross_received * FOUR_MEME_FEE * n_sell_txs
    fee_buy          = trade_bnb * FOUR_MEME_FEE
    gas_buy_bnb      = buy_gwei * GAS_BUY_LIMIT * 1e-9
    gas_sell_bnb     = GAS_SELL_GWEI * GAS_SELL_LIMIT * 1e-9 * n_sell_txs
    total_cost       = trade_bnb + fee_buy + gas_buy_bnb
    total_received   = gross_received - fee_sell_total - gas_sell_bnb
    return total_received - trade_bnb  # P&L net of initial capital (excluding gas already paid)


def compute_dead_pnl(final_mcap_bnb: float, entry_mcap_bnb: float,
                     trade_bnb: float, buy_gwei: float) -> float:
    """
    P&L for a dead trade (no KOL → exit at 120s).
    Uses final_mcap_bnb / entry_mcap_bnb ratio as the price return.
    """
    if entry_mcap_bnb <= 0:
        return -(trade_bnb * FOUR_MEME_FEE) - buy_gwei * GAS_BUY_LIMIT * 1e-9 \
               - GAS_SELL_GWEI * GAS_SELL_LIMIT * 1e-9
    price_return  = final_mcap_bnb / entry_mcap_bnb
    gross         = trade_bnb * price_return
    fee_buy       = trade_bnb * FOUR_MEME_FEE
    fee_sell      = gross * FOUR_MEME_FEE
    gas_buy_bnb   = buy_gwei * GAS_BUY_LIMIT * 1e-9
    gas_sell_bnb  = GAS_SELL_GWEI * GAS_SELL_LIMIT * 1e-9
    return gross - fee_sell - gas_sell_bnb - trade_bnb - fee_buy - gas_buy_bnb


# ── Walk-forward evaluation ───────────────────────────────────────────────────

def run_walkforward(train_week: str, test_week: str,
                    trade_bnb: float, buy_gwei: float,
                    kol_window_secs: float,
                    entry_premiums: list[float],
                    data_dir: Path):

    train_disc_path = data_dir / train_week / "dev_discovery.csv"
    kol_path        = data_dir / test_week  / "kol_prices.csv"
    dump_path       = data_dir / test_week  / "dump_prices.csv"

    for p in [train_disc_path, kol_path, dump_path]:
        if not p.exists():
            print(f"ERROR: {p} not found. Run pipeline for {train_week} and {test_week} first.")
            sys.exit(1)

    # Load train-week dev list
    train_devs_raw = read_csv(str(train_disc_path))
    train_wallets  = {r["dev_wallet"].lower() for r in train_devs_raw}
    train_by_wallet = {r["dev_wallet"].lower(): r for r in train_devs_raw}
    print(f"Train devs ({train_week}): {len(train_wallets)} wallets")

    # Load test-week KOL tokens, filtered to train devs
    kol_all  = read_csv(str(kol_path))
    dump_all = read_csv(str(dump_path))

    kol_test  = [r for r in kol_all  if r.get("dev_wallet","").lower() in train_wallets]
    dump_test = [r for r in dump_all if r.get("dev_wallet","").lower() in train_wallets]

    # Further filter KOL tokens by kol_window_secs (max_ms_after_create equivalent)
    kol_tradeable = [r for r in kol_test
                     if safe_float(r.get("secs_to_kol"), 9999) <= kol_window_secs
                     and r.get("entry_mcap_bnb") not in ("", None)
                     and r.get("peak_mcap_bnb")  not in ("", None)]
    kol_skipped   = len(kol_test) - len(kol_tradeable)

    dump_tradeable = [r for r in dump_test
                      if r.get("entry_mcap_bnb") not in ("", None)
                      and r.get("final_mcap_bnb") not in ("", None)]
    dump_dead      = [r for r in dump_test if r.get("had_any_trade_120s","0") == "0"]

    n_kol  = len(kol_tradeable)
    n_dump = len(dump_tradeable) + len(dump_dead)
    n_total = n_kol + n_dump
    actual_hit_rate = 100 * n_kol / n_total if n_total > 0 else 0

    print(f"\nTest week ({test_week}): {n_total} total tokens from train devs")
    print(f"  KOL hits (within {kol_window_secs}s): {n_kol}  "
          f"({actual_hit_rate:.1f}% hit rate)")
    print(f"  KOL hits skipped (>{kol_window_secs}s late): {kol_skipped}")
    print(f"  Dead trades (no KOL within 120s): {n_dump}")
    print(f"    └─ Completely dead (zero trades): {len(dump_dead)}")

    gas_buy_bnb  = buy_gwei * GAS_BUY_LIMIT * 1e-9
    gas_sell_bnb = GAS_SELL_GWEI * GAS_SELL_LIMIT * 1e-9
    print(f"\nGas per tx — buy: {gas_buy_bnb:.5f} BNB ({buy_gwei:.0f} gwei × {GAS_BUY_LIMIT//1000}k gas)")
    print(f"              sell: {gas_sell_bnb:.5f} BNB ({GAS_SELL_GWEI} gwei × {GAS_SELL_LIMIT//1000}k gas)")
    print(f"Trading fee: {FOUR_MEME_FEE*100:.0f}% buy + {FOUR_MEME_FEE*100:.0f}% per sell")
    print(f"Trade size: {trade_bnb} BNB")

    print(f"\n{'='*80}")
    print(f"WALK-FORWARD RESULTS  Train:{train_week} → Test:{test_week}")
    print(f"KOL window: {kol_window_secs}s  |  Buy gwei: {buy_gwei}  |  Trade: {trade_bnb} BNB")
    print(f"{'='*80}")
    hdr = (f"  {'Entry':>8}  {'N_KOL':>6}  {'N_Dead':>6}  {'HitRate':>8}  "
           f"{'AvgWin':>9}  {'AvgDead':>9}  {'EV/trade':>9}  "
           f"{'Total_BNB':>10}  {'ROI%':>8}")
    print(hdr)
    print(f"  {'-'*78}")

    results = []
    for ep in entry_premiums:
        entry_label = f"ideal" if ep == 0 else f"+{ep*100:.0f}%"
        entry_mult  = 1 + ep

        # ── KOL wins ──────────────────────────────────────────────────────────
        win_pnls = []
        for r in kol_tradeable:
            entry_bnb  = safe_float(r["entry_mcap_bnb"])
            peak_bnb   = safe_float(r["peak_mcap_bnb"])
            if entry_bnb is None or peak_bnb is None or entry_bnb <= 0:
                continue
            # Gross peak mult relative to first_trade event entry
            peak_mult_gross = peak_bnb / entry_bnb
            # Approx trailing exit floor: use final price from dump as a rough 90s proxy
            # (we don't have 90s price for KOL tokens; use peak × 0.7 trailing floor)
            trail_floor_mult = peak_mult_gross * (1 - TRAIL_PCT)

            gross, n_sells, _ = ladder_exit(
                peak_mult_gross, trail_floor_mult, trade_bnb, entry_mult)
            pnl = compute_pnl(gross, n_sells, trade_bnb, buy_gwei)
            win_pnls.append(pnl)

        # ── Dead trades ────────────────────────────────────────────────────────
        dead_pnls = []
        for r in dump_tradeable:
            entry_bnb = safe_float(r["entry_mcap_bnb"])
            final_bnb = safe_float(r["final_mcap_bnb"])
            if entry_bnb is None or final_bnb is None or entry_bnb <= 0:
                continue
            # Apply entry premium: we entered at entry_mcap × entry_mult
            # Price return at 120s = final_mcap / (entry_mcap × entry_mult)
            adj_final = final_bnb / (entry_bnb * entry_mult) * entry_bnb
            pnl = compute_dead_pnl(adj_final, entry_bnb, trade_bnb, buy_gwei)
            dead_pnls.append(pnl)

        # Completely dead: lose buy fee + buy gas + sell gas (no sell proceeds)
        for _ in dump_dead:
            gas_total = gas_buy_bnb + gas_sell_bnb
            fee_buy   = trade_bnb * FOUR_MEME_FEE
            dead_pnls.append(-(fee_buy + gas_total))

        if not win_pnls and not dead_pnls:
            continue

        n_wins   = len(win_pnls)
        n_d      = len(dead_pnls)
        avg_win  = sum(win_pnls)  / n_wins if n_wins > 0 else 0
        avg_dead = sum(dead_pnls) / n_d    if n_d > 0 else 0

        all_pnls     = win_pnls + dead_pnls
        ev_per_trade = sum(all_pnls) / len(all_pnls) if all_pnls else 0
        total_bnb    = sum(all_pnls)
        total_cost   = len(all_pnls) * trade_bnb
        roi_pct      = 100 * total_bnb / total_cost if total_cost > 0 else 0

        results.append({
            "entry": entry_label, "ep": ep,
            "n_wins": n_wins, "n_dead": n_d,
            "avg_win": avg_win, "avg_dead": avg_dead,
            "ev": ev_per_trade, "total": total_bnb, "roi": roi_pct
        })

        print(f"  {entry_label:>8}  {n_wins:>6}  {n_d:>6}  "
              f"{actual_hit_rate:>7.1f}%  "
              f"{avg_win:>+9.4f}  {avg_dead:>+9.4f}  "
              f"{ev_per_trade:>+9.4f}  {total_bnb:>+10.4f}  "
              f"{roi_pct:>+7.1f}%")

    # ── Per-dev breakdown (ideal entry only) ──────────────────────────────────
    print(f"\n{'─'*80}")
    print(f"PER-DEV BREAKDOWN (ideal entry, {kol_window_secs}s KOL window)")
    print(f"{'─'*80}")
    print(f"  {'Dev':<6}  {'30dHit':>7}  {'WkHit':>7}  {'N_kol':>6}  "
          f"{'N_dead':>6}  {'AvgWin':>9}  {'AvgDead':>9}  {'EV/tr':>8}  {'Total':>8}")
    print(f"  {'-'*78}")

    devs = sorted({r.get("dev_wallet","").lower() for r in kol_test + dump_test} - {""})
    for wallet in devs:
        dev_kol  = [r for r in kol_tradeable if r.get("dev_wallet","").lower() == wallet]
        dev_dump = [r for r in dump_tradeable + dump_dead
                    if r.get("dev_wallet","").lower() == wallet]

        if not dev_kol and not dev_dump:
            continue

        disc = train_by_wallet.get(wallet, {})
        hit_30d = safe_float(disc.get("hit_rate_pct"))
        dev_name = dev_kol[0]["dev_name"] if dev_kol else (
                   dev_dump[0]["dev_name"] if dev_dump else wallet[:6])

        wk_total = len(dev_kol) + len(dev_dump)
        wk_hit   = 100 * len(dev_kol) / wk_total if wk_total > 0 else 0

        # Compute P&L at ideal entry
        w_pnls = []
        for r in dev_kol:
            entry_bnb = safe_float(r["entry_mcap_bnb"])
            peak_bnb  = safe_float(r["peak_mcap_bnb"])
            if not entry_bnb or not peak_bnb or entry_bnb <= 0:
                continue
            pm = peak_bnb / entry_bnb
            gross, ns, _ = ladder_exit(pm, pm * (1-TRAIL_PCT), trade_bnb, 1.0)
            w_pnls.append(compute_pnl(gross, ns, trade_bnb, buy_gwei))

        d_pnls = []
        for r in dev_dump:
            if r.get("had_any_trade_120s","0") == "0":
                d_pnls.append(-(trade_bnb * FOUR_MEME_FEE + gas_buy_bnb + gas_sell_bnb))
                continue
            e = safe_float(r.get("entry_mcap_bnb"))
            f = safe_float(r.get("final_mcap_bnb"))
            if e and f and e > 0:
                d_pnls.append(compute_dead_pnl(f, e, trade_bnb, buy_gwei))

        all_p = w_pnls + d_pnls
        if not all_p:
            continue
        avg_w  = sum(w_pnls)/len(w_pnls)  if w_pnls else 0
        avg_d  = sum(d_pnls)/len(d_pnls)  if d_pnls else 0
        ev     = sum(all_p) / len(all_p)
        total  = sum(all_p)
        h30s   = f"{hit_30d:.1f}%" if hit_30d is not None else "  —  "

        mark = " ★" if ev > 0 and len(dev_kol) >= 3 else ""
        print(f"  {dev_name:<6}  {h30s:>7}  {wk_hit:>6.1f}%  "
              f"{len(dev_kol):>6}  {len(dev_dump):>6}  "
              f"{avg_w:>+9.4f}  {avg_d:>+9.4f}  "
              f"{ev:>+8.4f}  {total:>+8.4f}{mark}")

    # ── Sensitivity to KOL window and gwei ────────────────────────────────────
    print(f"\n{'─'*80}")
    print(f"SENSITIVITY — varying KOL window and buy gwei (ideal entry)")
    print(f"{'─'*80}")
    print(f"  {'Window':>8}  {'Gwei':>6}  {'N_kol':>6}  {'HitRate':>8}  "
          f"{'EV/trade':>10}  {'ROI%':>8}")
    print(f"  {'-'*60}")

    for window in [10, 30, 60, 120]:
        kt = [r for r in kol_test
              if safe_float(r.get("secs_to_kol"), 9999) <= window
              and r.get("entry_mcap_bnb") not in ("", None)
              and r.get("peak_mcap_bnb")  not in ("", None)]
        nt = len(kt) + n_dump
        hr = 100 * len(kt) / nt if nt > 0 else 0

        for gwei in [3, 5, 12, 60]:
            gas_b = gwei * GAS_BUY_LIMIT * 1e-9
            wp = []
            for r in kt:
                e = safe_float(r["entry_mcap_bnb"])
                pk = safe_float(r["peak_mcap_bnb"])
                if not e or not pk or e <= 0:
                    continue
                pm = pk / e
                gross, ns, _ = ladder_exit(pm, pm*(1-TRAIL_PCT), trade_bnb, 1.0)
                wp.append(compute_pnl(gross, ns, trade_bnb, gwei))
            dp = []
            for r in dump_tradeable:
                e = safe_float(r.get("entry_mcap_bnb"))
                f = safe_float(r.get("final_mcap_bnb"))
                if e and f and e > 0:
                    dp.append(compute_dead_pnl(f, e, trade_bnb, gwei))
            for _ in dump_dead:
                dp.append(-(trade_bnb*FOUR_MEME_FEE + gwei*GAS_BUY_LIMIT*1e-9 + gas_sell_bnb))

            all_p = wp + dp
            ev = sum(all_p)/len(all_p) if all_p else 0
            cost = len(all_p) * trade_bnb
            roi  = 100*sum(all_p)/cost if cost > 0 else 0
            star = " ★" if ev > 0 else ""
            print(f"  {window:>6}s  {gwei:>5}g  {len(kt):>6}  {hr:>7.1f}%  "
                  f"{ev:>+10.5f}  {roi:>+7.1f}%{star}")
        print()


# ── Entry point ───────────────────────────────────────────────────────────────

def main():
    p = argparse.ArgumentParser(description="Walk-forward dev-snipe backtest")
    p.add_argument("--train-week", default="2026-W14", help="Training week (dev discovery)")
    p.add_argument("--test-week",  default="2026-W15", help="Test week (evaluation)")
    p.add_argument("--trade-bnb",  type=float, default=0.04)
    p.add_argument("--buy-gwei",   type=float, default=5.0,
                   help="Gas price for buy tx (copy=5, fast_copy=60, front_run≈12)")
    p.add_argument("--kol-window", type=float, default=30,
                   help="Max seconds after TOKEN_CREATE to accept KOL signal (config=10)")
    p.add_argument("--data-dir",   default="data/weekly")
    args = p.parse_args()

    data_dir = Path(args.data_dir)
    run_walkforward(
        train_week     = args.train_week,
        test_week      = args.test_week,
        trade_bnb      = args.trade_bnb,
        buy_gwei       = args.buy_gwei,
        kol_window_secs = args.kol_window,
        entry_premiums = [0.0, 0.10, 0.20],
        data_dir       = data_dir,
    )


if __name__ == "__main__":
    main()
