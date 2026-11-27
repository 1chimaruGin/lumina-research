"""
refresh_golden_pairs.py — compute (dev, KOL) pair profitability from
weekly_tokens using HONEST realistic costs (no look-ahead bias). Writes
profitable pairs to lumina.golden_pairs for the live trader to consume.

Algorithm:
  For each (dev, kol_name) pair in weekly_tokens (KOL arrived ≤15s):
    Simulate every trade:
      Entry mcap   = mcap at first checkpoint ≥ (kol_arrival + 2s poll lag)
      Exit         = trailing stop 30% off running peak
                     OR -10% SL OR 20× TP OR +30s timeout
      Cost model   = 1% fee/side + size-aware bonding-curve slippage + $1.92 gas
    Compute PF, total_pnl_usd at SIZE_BNB=0.07
  Output pairs with PF≥1.5, n≥8, total_pnl_usd>0.

Run weekly (or after migrate_weekly_to_ch.py). Live trader reads
`golden_pairs_active` view on startup.
"""
import argparse
import os
import sys
from collections import defaultdict
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from db import get_client

BNB_USD       = 640.0
SIZE_BNB      = 0.07           # the size where pair PF stabilizes well
FEE_PER_SIDE  = 0.01
GAS_RT_BNB    = 0.0029         # 5 gwei × 290k × 2 (verified from real tx receipts)
CHECKPOINTS   = [5, 10, 15, 30, 45, 60, 120]

# Strategy params (validated honest, no look-ahead)
KOL_MAX_T_SEC = 15
POLL_DELAY_S  = 2
HOLD_MAX_S    = 30
TRAIL_PCT     = 0.30
SL_PCT        = 0.10
TP_X          = 20.0
DROP_KOLS     = {"E", "H", "I"}

# Pair acceptance criteria
MIN_TRADES    = 8
MIN_PF        = 1.5


def slip_per_side(size_bnb: float, mcap_usd: float) -> float:
    """Bonding-curve slippage: size / V_bnb. V_bnb ≈ mcap_usd / 640."""
    V = mcap_usd / BNB_USD
    if V <= 0:
        return 0.5
    return min(0.5, size_bnb / V)


def pnl_usd(entry: float, exit_: float, size: float) -> float:
    """PnL in USD with realistic size-aware slip + real gas."""
    if entry is None or entry <= 0 or exit_ is None:
        return None
    slip = slip_per_side(size, entry)
    g = exit_ / entry
    n = g * (1 - FEE_PER_SIDE - slip) ** 2
    p_bnb = size * n - size - GAS_RT_BNB
    return p_bnb * BNB_USD


def first_cp(t: float) -> int:
    for cp in CHECKPOINTS:
        if cp >= t:
            return cp
    return CHECKPOINTS[-1]


def simulate_pair_trade(row: dict) -> float:
    """Apply WSS-realistic entry + trailing-stop exit. Returns USD PnL or None."""
    if (row["secs_to_kol"] is None
            or row["secs_to_kol"] > KOL_MAX_T_SEC
            or row["kol_name"] in DROP_KOLS):
        return None

    entry_t = first_cp(row["secs_to_kol"] + POLL_DELAY_S)
    em = row.get(f"m{entry_t}")
    if em is None or em <= 0:
        return None

    running_max = em
    last = em
    exit_ = None
    for cp in CHECKPOINTS:
        if cp <= entry_t: continue
        if cp > entry_t + HOLD_MAX_S:
            exit_ = last
            break
        mt = row.get(f"m{cp}")
        if mt is None: continue
        last = mt
        if mt > running_max: running_max = mt
        if mt <= em * (1 - SL_PCT):    exit_ = em * (1 - SL_PCT); break
        if mt >= em * TP_X:             exit_ = em * TP_X;          break
        if running_max >= em * 1.20 and mt <= running_max * (1 - TRAIL_PCT):
            exit_ = mt; break
    if exit_ is None: exit_ = last

    return pnl_usd(em, exit_, SIZE_BNB)


def _current_iso_week() -> str:
    """ISO week string for today, e.g. '2026-W18'."""
    iso_yr, iso_wk, _ = datetime.now(timezone.utc).isocalendar()
    return f"{iso_yr}-W{iso_wk:02d}"


def fetch_pair_history(client, since_week: str = None, exclude_current_week: bool = True):
    """Fetch all weekly_tokens rows we'll evaluate. Excludes current ISO week
    by default — that data is partial and including it leaks future outcomes
    into the gate used to score live trades."""
    cond = ["has_kol = 1", "first_kol_name IS NOT NULL"]
    if since_week:
        cond.append(f"week >= '{since_week}'")
    if exclude_current_week:
        cur = _current_iso_week()
        cond.append(f"week < '{cur}'")
    where_sql = "WHERE " + " AND ".join(cond)
    rows = client.query(f"""
        SELECT
          week, dev_name, first_kol_name, secs_to_kol,
          entry_mcap_usd, peak_mcap_usd,
          mcap_t5s_usd, mcap_t10s_usd, mcap_t15s_usd,
          mcap_t30s_usd, mcap_t45s_usd, mcap_t60s_usd, mcap_t120s_usd
        FROM weekly_tokens
        {where_sql}
    """).result_rows
    out = []
    for r in rows:
        out.append({
            "week": r[0], "dev_name": r[1], "kol_name": r[2],
            "secs_to_kol": float(r[3]) if r[3] is not None else None,
            "entry": float(r[4]) if r[4] is not None else None,
            "peak":  float(r[5]) if r[5] is not None else None,
            "m5":    float(r[6]) if r[6] is not None else None,
            "m10":   float(r[7]) if r[7] is not None else None,
            "m15":   float(r[8]) if r[8] is not None else None,
            "m30":   float(r[9]) if r[9] is not None else None,
            "m45":   float(r[10]) if r[10] is not None else None,
            "m60":   float(r[11]) if r[11] is not None else None,
            "m120":  float(r[12]) if r[12] is not None else None,
        })
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since-week", default=None,
                    help="Only use weeks >= this (e.g., 2026-W10). Default: last 6 weeks.")
    ap.add_argument("--lookback-weeks", type=int, default=6,
                    help="If --since-week not given, use this many recent weeks. "
                         "Validated 6 weeks gives $138/day (vs $127 for 8wk, $72 for 12wk).")
    args = ap.parse_args()

    # If --since-week not specified, derive from --lookback-weeks. Anchor to
    # the current ISO week (NOT max(week) in CH) so that whether or not the
    # ingest has reached the current week, we always look back from "today".
    if args.since_week is None:
        cur_yr, cur_wk, _ = datetime.now(timezone.utc).isocalendar()
        target_wk = cur_wk - args.lookback_weeks
        target_yr = cur_yr
        while target_wk < 1:
            target_yr -= 1
            target_wk += 52
        args.since_week = f"{target_yr}-W{target_wk:02d}"
        print(f"  Auto: --since-week={args.since_week} (last {args.lookback_weeks} weeks BEFORE current ISO week {cur_yr}-W{cur_wk:02d})")

    client = get_client()
    print(f"=== refresh_golden_pairs (size={SIZE_BNB} BNB, gas=${GAS_RT_BNB*BNB_USD:.2f}) ===")

    rows = fetch_pair_history(client, since_week=args.since_week)
    print(f"  Loaded {len(rows)} KOL token rows from weekly_tokens")

    # Group by (dev, KOL) and simulate
    by_pair = defaultdict(list)
    for r in rows:
        if r["dev_name"] is None or r["kol_name"] is None: continue
        p = simulate_pair_trade(r)
        if p is not None:
            by_pair[(r["dev_name"], r["kol_name"])].append(p)

    # Score each pair
    now = datetime.now(timezone.utc)
    out_rows = []
    for (dev, kol), ps in by_pair.items():
        n = len(ps)
        wins = sum(1 for p in ps if p > 0)
        winners = [p for p in ps if p > 0]
        losers  = [p for p in ps if p < 0]
        pf = sum(winners) / -sum(losers) if losers else 999.0
        total = sum(ps)
        out_rows.append((
            dev, kol, n, wins,
            100.0 * wins / max(1, n),
            float(pf),
            float(total),
            float(total / max(1, n)),
            now,
        ))

    # Sort by total PnL for printing
    out_rows.sort(key=lambda x: -x[6])

    print(f"\n  Computed {len(out_rows)} (dev, KOL) pairs total")
    qualified = [r for r in out_rows if r[2] >= MIN_TRADES and r[5] >= MIN_PF and r[6] > 0]
    print(f"  Qualifying (PF≥{MIN_PF}, n≥{MIN_TRADES}, total>0): {len(qualified)}")
    print(f"\n  Top 15 pairs:")
    print(f"    {'dev':<6} {'kol':<3}  {'n':>4} {'win%':>5} {'PF':>5} {'$total':>9} {'$/trade':>8}")
    for r in qualified[:15]:
        print(f"    {r[0]:<6} {r[1]:<3}  {r[2]:>4} {r[4]:>4.1f}% {r[5]:>4.2f} ${r[6]:>+8,.0f} ${r[7]:>+7.2f}")

    # Write ALL pairs (not just qualified — let view filter on read)
    if out_rows:
        # Wipe old rows by overwriting via ReplacingMergeTree
        client.insert("golden_pairs", out_rows, column_names=[
            "dev_name", "kol_name", "n_trades", "n_wins",
            "win_pct", "profit_factor", "total_pnl_usd", "avg_pnl_usd",
            "last_updated",
        ])
        print(f"\n  ✓ {len(out_rows)} rows written to lumina.golden_pairs")

    # Verify
    n_active = client.query(
        "SELECT count() FROM golden_pairs_active"
    ).result_rows[0][0]
    print(f"  golden_pairs_active view: {n_active} pairs (used by live trader)")


if __name__ == "__main__":
    main()
