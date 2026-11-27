"""
refined_filter_backtest.py — honest walk-forward of additional entry gates
derived from winner/loser pattern analysis.

Baseline = current live config:
  - Golden-pair gate (PF≥1.5, n≥8 from past 6w)
  - KOL_MAX=15s, drop {E,H,I}
  - SL=10%, trail=30% (after +20%), TP=20×, hold=30s
  - SIZE_BNB=0.10, Kelly cap=3.0
  - Real costs: 1% fee/side + slip=size/V_bnb + $1.86 gas RT

Candidate gates (only using pre-entry observables):
  G1: entry_mcap < $8000
  G2: secs_to_kol >= 4 (skip the too-fast bucket)
  G3: buyers at entry checkpoint in [2, 50)
  G4: drop KOL N too (E,H,I,N)
  G5: pre-entry mcap pump (entry/m5) >= 1.05 (skip weak starts)
  G6: combined "premium" (G1+G2+G3+G4)

Reports per-config: trades, win%, PF, total $, $/day.
"""
import os, sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from db import get_client

BNB_USD       = 640.0
SIZE_BNB      = 0.10
FEE_PER_SIDE  = 0.01
GAS_RT_BNB    = 0.0029
CHECKPOINTS   = [5, 10, 15, 30, 45, 60, 120]

KOL_MAX_T_SEC = 15
POLL_DELAY_S  = 2
HOLD_MAX_S    = 30
TRAIL_PCT     = 0.30
SL_PCT        = 0.05  # matches live trader (tightened from 10%)
TP_X          = 20.0
KELLY_CAP     = 3.0

DAYS_PER_WEEK = 7


def slip(size_bnb, mcap_usd):
    V = mcap_usd / BNB_USD
    if V <= 0: return 0.5
    return min(0.5, size_bnb / V)


def first_cp(t):
    for cp in CHECKPOINTS:
        if cp >= t: return cp
    return CHECKPOINTS[-1]


MAX_POSITION_BNB_BT = 0.30  # match live trader cap


def kelly_size(pf, feature_mult=1.0):
    base = SIZE_BNB * min(KELLY_CAP, max(0.5, pf / 2.0))
    return min(MAX_POSITION_BNB_BT, base * feature_mult)


def pnl(em, ex, size_bnb):
    """Honest cost model: slip-in uses entry V_bnb, slip-out uses exit V_bnb.
    Matches live_paper_trade.py _close() exactly. Earlier version used entry V
    on both sides, which understated loss slippage and overstated winner slip.
    """
    if em is None or em <= 0 or ex is None: return None
    slip_in  = slip(size_bnb, em)
    slip_out = slip(size_bnb, ex)
    g = ex / em
    n = g * (1 - FEE_PER_SIDE - slip_in) * (1 - FEE_PER_SIDE - slip_out)
    return (size_bnb * n - size_bnb - GAS_RT_BNB) * BNB_USD


def simulate(row, pair_pf, gates):
    """Return (pnl_usd, exit_reason) or (None, skip_reason)."""
    if row["secs_to_kol"] is None or row["secs_to_kol"] > KOL_MAX_T_SEC:
        return None, "no_kol"
    drop_kols = {"E", "H", "I"}
    if gates.get("drop_N"): drop_kols.add("N")
    if row["kol_name"] in drop_kols:
        return None, "kol_drop"

    entry_t = first_cp(row["secs_to_kol"] + POLL_DELAY_S)
    em = row.get(f"m{entry_t}")
    if em is None or em <= 0:
        return None, "no_em"

    # PRE-ENTRY filters (honest — only past observables)
    if gates.get("max_em") and em > gates["max_em"]:
        return None, f"em>{gates['max_em']}"
    if gates.get("min_secs") and row["secs_to_kol"] < gates["min_secs"]:
        return None, f"secs<{gates['min_secs']}"

    # buyers at entry
    b_entry = row.get(f"b{entry_t}")
    if gates.get("buyer_min") is not None and (b_entry is None or b_entry < gates["buyer_min"]):
        return None, f"b<{gates['buyer_min']}"
    if gates.get("buyer_max") is not None and b_entry is not None and b_entry >= gates["buyer_max"]:
        return None, f"b>={gates['buyer_max']}"

    # pre-entry pump (em / m5) — only known if entry_t > 5
    if gates.get("min_pump_5") and entry_t > 5:
        m5 = row.get("m5")
        if m5 and m5 > 0:
            ratio = em / m5
            if ratio < gates["min_pump_5"]:
                return None, f"pump<{gates['min_pump_5']}"

    # Feature-based Kelly multiplier (multiplicative bonuses)
    fm = 1.0
    if gates.get("feat_em_under"):
        thr, mult = gates["feat_em_under"]
        if em < thr: fm *= mult
    if gates.get("feat_secs_at_least"):
        thr, mult = gates["feat_secs_at_least"]
        if row["secs_to_kol"] >= thr: fm *= mult
    if gates.get("feat_buyer_band"):
        lo, hi, mult = gates["feat_buyer_band"]
        b_entry = row.get(f"b{entry_t}")
        if b_entry is not None and lo <= b_entry < hi: fm *= mult
    if gates.get("feat_kol_topwins"):
        top, mult = gates["feat_kol_topwins"]
        if row["kol_name"] in top: fm *= mult
    fm = min(2.0, max(0.5, fm))  # safety bounds
    sz = kelly_size(pair_pf, fm)

    # Trailing stop simulation
    running_max = em
    last = em
    exit_, reason = None, "timeout"
    for cp in CHECKPOINTS:
        if cp <= entry_t: continue
        if cp > entry_t + HOLD_MAX_S:
            exit_, reason = last, "timeout"; break
        mt = row.get(f"m{cp}")
        if mt is None: continue
        last = mt
        if mt > running_max: running_max = mt
        if mt <= em * (1 - SL_PCT):
            exit_, reason = em * (1 - SL_PCT), "sl"; break
        if mt >= em * TP_X:
            exit_, reason = em * TP_X, "tp"; break
        if running_max >= em * 1.20 and mt <= running_max * (1 - TRAIL_PCT):
            exit_, reason = mt, "trail"; break
    if exit_ is None:
        exit_, reason = last, "end"

    return pnl(em, exit_, sz), reason


def fetch_rows(client, since_week):
    return client.query(f"""
        SELECT
          week, dev_name, first_kol_name, secs_to_kol, create_time,
          entry_mcap_usd,
          mcap_t5s_usd,  mcap_t10s_usd, mcap_t15s_usd,
          mcap_t30s_usd, mcap_t45s_usd, mcap_t60s_usd, mcap_t120s_usd,
          uniq_buyers_t5s,  uniq_buyers_t10s, uniq_buyers_t15s,
          uniq_buyers_t30s, uniq_buyers_t45s, uniq_buyers_t60s, uniq_buyers_t120s,
          migrated
        FROM weekly_tokens
        WHERE has_kol = 1 AND first_kol_name IS NOT NULL AND week >= '{since_week}'
    """).result_rows


def to_dicts(rows):
    out = []
    for r in rows:
        out.append({
            "week": r[0], "dev_name": r[1], "kol_name": r[2],
            "secs_to_kol": float(r[3]) if r[3] is not None else None,
            "create_time": r[4],
            "entry": float(r[5]) if r[5] else None,
            "m5":   float(r[6])  if r[6]  else None,
            "m10":  float(r[7])  if r[7]  else None,
            "m15":  float(r[8])  if r[8]  else None,
            "m30":  float(r[9])  if r[9]  else None,
            "m45":  float(r[10]) if r[10] else None,
            "m60":  float(r[11]) if r[11] else None,
            "m120": float(r[12]) if r[12] else None,
            "b5":   r[13], "b10":  r[14], "b15":  r[15],
            "b30":  r[16], "b45":  r[17], "b60":  r[18], "b120": r[19],
            "migrated": r[20],
        })
    return out


def compute_pairs_walk_forward(client, week_list, lookback=6):
    """For each week W, compute golden pairs from W-lookback..W-1."""
    pairs_by_week = {}
    for w in week_list:
        # parse W → year/week
        yr, wk = w.split("-W"); yr, wk = int(yr), int(wk)
        cutoff_wk = wk - lookback
        cutoff_yr = yr
        if cutoff_wk < 1:
            cutoff_yr -= 1; cutoff_wk += 52
        cutoff = f"{cutoff_yr}-W{cutoff_wk:02d}"
        rows = client.query(f"""
            SELECT dev_name, first_kol_name, secs_to_kol, entry_mcap_usd,
                   mcap_t5s_usd, mcap_t10s_usd, mcap_t15s_usd,
                   mcap_t30s_usd, mcap_t45s_usd, mcap_t60s_usd, mcap_t120s_usd
            FROM weekly_tokens
            WHERE has_kol=1 AND first_kol_name IS NOT NULL
              AND week >= '{cutoff}' AND week < '{w}'
        """).result_rows
        # simulate each at SIZE=0.07 (the design size)
        by_pair = defaultdict(list)
        for r in rows:
            d = {
                "dev_name": r[0], "kol_name": r[1],
                "secs_to_kol": float(r[2]) if r[2] is not None else None,
                "entry": float(r[3]) if r[3] else None,
                "m5":   float(r[4])  if r[4]  else None,
                "m10":  float(r[5])  if r[5]  else None,
                "m15":  float(r[6])  if r[6]  else None,
                "m30":  float(r[7])  if r[7]  else None,
                "m45":  float(r[8])  if r[8]  else None,
                "m60":  float(r[9])  if r[9]  else None,
                "m120": float(r[10]) if r[10] else None,
            }
            if d["secs_to_kol"] is None or d["secs_to_kol"] > KOL_MAX_T_SEC: continue
            if d["kol_name"] in {"E", "H", "I"}: continue
            entry_t = first_cp(d["secs_to_kol"] + POLL_DELAY_S)
            em = d.get(f"m{entry_t}")
            if em is None or em <= 0: continue
            running_max = em; last = em; exit_ = None
            for cp in CHECKPOINTS:
                if cp <= entry_t: continue
                if cp > entry_t + HOLD_MAX_S: exit_ = last; break
                mt = d.get(f"m{cp}")
                if mt is None: continue
                last = mt
                if mt > running_max: running_max = mt
                if mt <= em * (1 - SL_PCT): exit_ = em * (1 - SL_PCT); break
                if mt >= em * TP_X:          exit_ = em * TP_X;        break
                if running_max >= em * 1.20 and mt <= running_max * (1 - TRAIL_PCT):
                    exit_ = mt; break
            if exit_ is None: exit_ = last
            p = pnl(em, exit_, 0.07)
            if p is not None:
                by_pair[(d["dev_name"], d["kol_name"])].append(p)
        # qualify
        active = {}
        for (dev, kol), ps in by_pair.items():
            if len(ps) < 8: continue
            wins = [p for p in ps if p > 0]; losses = [p for p in ps if p < 0]
            pf = sum(wins) / -sum(losses) if losses else 999.0
            total = sum(ps)
            if pf >= 1.5 and total > 0:
                active[(dev, kol)] = pf
        pairs_by_week[w] = active
    return pairs_by_week


def run_variant(rows_by_week, pairs_by_week, gates, label, per_week=False):
    pnl_total = 0.0
    n = wins = 0
    n_skip = 0
    by_reason = defaultdict(int)
    week_pnl = {}
    for week, rows in rows_by_week.items():
        active = pairs_by_week.get(week, {})
        wp = 0.0
        for r in rows:
            key = (r["dev_name"], r["kol_name"])
            if key not in active:
                n_skip += 1; continue
            pf = active[key]
            p, reason = simulate(r, pf, gates)
            if p is None:
                by_reason[f"pre:{reason}"] += 1; continue
            n += 1
            if p > 0: wins += 1
            pnl_total += p
            wp += p
            by_reason[f"exit:{reason}"] += 1
        week_pnl[week] = wp
    win_pct = 100 * wins / max(1, n)
    n_weeks = len(rows_by_week)
    days = n_weeks * DAYS_PER_WEEK
    daily = pnl_total / max(1, days)
    print(f"  {label:<32}  n={n:>4}  win={win_pct:5.1f}%  total=${pnl_total:>+9,.0f}  ${daily:>+6.1f}/day")
    if per_week:
        for w, wp in sorted(week_pnl.items()):
            mark = "✓" if wp > 0 else "✗"
            print(f"      {w}  {mark}  ${wp:>+8.2f}  (${wp/7:>+6.1f}/day)")
    return pnl_total, n, daily, week_pnl


def main():
    client = get_client()
    # Determine weeks to walk
    weeks = [r[0] for r in client.query(
        "SELECT DISTINCT week FROM weekly_tokens WHERE has_kol=1 ORDER BY week"
    ).result_rows]
    # Need at least 6w pre-history; use weeks that have lookback available
    eval_weeks = weeks[6:]  # weeks 7..end
    print(f"=== refined-filter walk-forward ({len(eval_weeks)} weeks: {eval_weeks[0]}..{eval_weeks[-1]}) ===")
    print(f"  size={SIZE_BNB} BNB · gas=${GAS_RT_BNB*BNB_USD:.2f}/RT · 6w rolling pair window\n")

    print("  fetching rows + computing rolling golden-pair sets...")
    rows_by_week = {}
    for w in eval_weeks:
        rows_by_week[w] = to_dicts(fetch_rows(client, w))
        # only keep this week's rows
        rows_by_week[w] = [r for r in rows_by_week[w] if r["week"] == w]
    pairs_by_week = compute_pairs_walk_forward(client, eval_weeks, lookback=6)
    n_total = sum(len(v) for v in rows_by_week.values())
    avg_pairs = sum(len(v) for v in pairs_by_week.values()) / max(1, len(pairs_by_week))
    print(f"  total rows: {n_total}, avg active pairs/week: {avg_pairs:.0f}\n")

    # Variants
    variants = [
        ("baseline (current live)",                {}),
        ("M7: em<8k 1.3× + TOP{A,D,O} 1.5×",       {"feat_em_under": (8000, 1.3), "feat_kol_topwins": ({"A","D","O"}, 1.5)}),
        ("S1: M7 + secs≥6 1.3×",                   {"feat_em_under": (8000, 1.3), "feat_kol_topwins": ({"A","D","O"}, 1.5), "feat_secs_at_least": (6, 1.3)}),
        ("S2: em<8k 1.4× + TOP{A,D,O} 1.4× + s≥4 1.2×", {"feat_em_under": (8000, 1.4), "feat_kol_topwins": ({"A","D","O"}, 1.4), "feat_secs_at_least": (4, 1.2)}),
        ("S3: em<8k 1.5× + TOP{A,D} 1.5× + s≥6 1.3×",   {"feat_em_under": (8000, 1.5), "feat_kol_topwins": ({"A","D"}, 1.5), "feat_secs_at_least": (6, 1.3)}),
        ("S4: em<5k 1.6× + TOP 1.4× + s≥6 1.3×",   {"feat_em_under": (5000, 1.6), "feat_kol_topwins": ({"A","D","O"}, 1.4), "feat_secs_at_least": (6, 1.3)}),
        ("S5: em<6k 1.4× + TOP 1.4× + b∈[2,30] 1.2×", {"feat_em_under": (6000, 1.4), "feat_kol_topwins": ({"A","D","O"}, 1.4), "feat_buyer_band": (2, 30, 1.2)}),
        ("S6: em<8k 1.5× + TOP 1.5× + s≥6 1.5×",   {"feat_em_under": (8000, 1.5), "feat_kol_topwins": ({"A","D","O"}, 1.5), "feat_secs_at_least": (6, 1.5)}),
        ("S7: M7 stronger (1.5×, 1.7×)",           {"feat_em_under": (8000, 1.5), "feat_kol_topwins": ({"A","D","O"}, 1.7)}),
        ("S8: M7 weaker (1.2×, 1.3×)",             {"feat_em_under": (8000, 1.2), "feat_kol_topwins": ({"A","D","O"}, 1.3)}),
        ("S9: just secs≥6 1.7×",                   {"feat_secs_at_least": (6, 1.7)}),
        ("S10: just secs≥4 1.4×",                  {"feat_secs_at_least": (4, 1.4)}),
    ]
    print("  Variant                          n     win    total      $/day")
    print("  " + "-" * 76)
    results = []
    for label, gates in variants:
        total, n, daily, _ = run_variant(rows_by_week, pairs_by_week, gates, label)
        results.append((label, daily, total, n, gates))

    # Best
    print()
    results.sort(key=lambda x: -x[1])
    print("  Top 3 by $/day:")
    for label, daily, total, n, _ in results[:3]:
        print(f"    ${daily:+.1f}/day  n={n}  total=${total:+,.0f}  {label}")

    # Per-week breakdown of the best
    best = results[0]
    print(f"\n  ── Per-week PnL for {best[0]} ──")
    run_variant(rows_by_week, pairs_by_week, best[4], "  best", per_week=True)
    print(f"\n  ── Per-week PnL for baseline ──")
    run_variant(rows_by_week, pairs_by_week, {}, "  baseline", per_week=True)


if __name__ == "__main__":
    main()
