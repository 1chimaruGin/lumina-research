"""
full_walkforward_w01_w17.py — week-by-week walk-forward of the CURRENT live
strategy across all 17 historical weeks. Designed for full transparency:

CORRECTNESS GUARANTEES (audit checklist)
========================================

1. Walk-forward pair discovery
   For each evaluation week W:
     pairs(W) = qualified pairs from weeks [max(W-6, W01) .. W-1]
   Strict `< W` exclusion. The query never sees week W when scoring its own pairs.

2. No look-ahead anywhere
   - Entry mcap        = checkpoint mcap at first cp ≥ kol_arrival + POLL_DELAY_S
   - secs_to_kol       = computed from on-chain block timestamps (truth)
   - kol_name          = observed KOL buy in the +33 block window
   - peak/low/exit     = ONLY checkpoints DURING hold window (≤30s post-entry)
   - pair_pf           = computed from prior weeks only (see #1)
   - feature multipliers use only pre-entry observables (em, secs_to_kol, kol_name)
   - NO use of `peak_mcap_usd` (the lifetime peak field that caused the
     prior +$102k headline bias) — see feedback_lookahead_bias.md

3. Cost model = live trader (verified)
   - Fee:  1% per side
   - Slip: bonding curve = size_bnb / V_bnb_at_THAT_side
           (entry slip uses entry V, exit slip uses exit V — matches _close())
   - Gas:  0.0029 BNB / round trip ($1.86 at $640 BNB)

4. Position size = live trader
   actual_size = SIZE_BNB × kelly(pf) × feat_mult
              capped at MAX_POSITION_BNB (0.30)
   - Kelly:    min(KELLY_CAP=3.0, max(0.5, pair_PF/2))
   - feat:     em<8000 ×1.5  ·  KOL∈{A,D} ×1.5  ·  secs_to_kol≥6 ×1.3
               bounded [0.5, 2.0]

5. Entry / exit rules = live trader
   Entry:  KOL must arrive ≤15s, NOT in {E,H,I}, (dev,KOL)∈active_pairs
   Exit:   SL=5%, TP=20×, trail=30% (after +20%), timeout=+30s

W01 has no prior weeks — gets 0 trades by construction. W02-W06 use the
expanding lookback, capped at 6 weeks once available.

Run:
  python3 launchpad-snipe/tools/full_walkforward_w01_w17.py
"""
import os, sys
from collections import defaultdict
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from db import get_client

# ── Live strategy params (mirror live_paper_trade.py exactly) ───────────────
BNB_USD          = 640.0
SIZE_BNB         = 0.10
FEE_PER_SIDE     = 0.01
GAS_RT_BNB       = 0.0029
CHECKPOINTS      = [5, 10, 15, 30, 45, 60, 120]

KOL_MAX_T_SEC    = 15
POLL_DELAY_S     = 2          # conservative; WSS now ~1s — live should match or beat
HOLD_MAX_S       = 30
TRAIL_PCT        = 0.30
SL_PCT           = 0.05
TP_X             = 20.0
LOSS_KOLS        = {"E", "H", "I"}

KELLY_CAP        = 3.0
MAX_POSITION_BNB = 0.30

# S3 feature multipliers
FEAT_LOW_EM_USD  = 8000.0
FEAT_LOW_EM_MULT = 1.5
FEAT_TOP_KOLS    = {"A", "D"}
FEAT_TOP_KOL_MULT = 1.5
FEAT_MIN_SECS    = 6.0
FEAT_SECS_MULT   = 1.3
FEAT_MULT_MAX    = 2.0
FEAT_MULT_MIN    = 0.5

# Pair qualification (matches refresh_golden_pairs.py)
PAIR_MIN_TRADES  = 8
PAIR_MIN_PF      = 1.5
PAIR_DESIGN_SIZE = 0.07       # size used to score pairs (the "design size")

LOOKBACK_WEEKS_MAX = 6        # rolling window cap


# ── Cost model ──────────────────────────────────────────────────────────────

def slip(size_bnb, mcap_usd):
    """size-aware slip per side; capped at 50% (≈ totally illiquid)."""
    if mcap_usd <= 0: return 0.5
    V_bnb = mcap_usd / BNB_USD
    return min(0.5, size_bnb / V_bnb)


def pnl_usd(em, ex, size_bnb):
    """Honest PnL: slip-in uses entry V, slip-out uses exit V (matches live)."""
    if em is None or em <= 0 or ex is None: return None
    slip_in  = slip(size_bnb, em)
    slip_out = slip(size_bnb, ex)
    g = ex / em
    n = g * (1 - FEE_PER_SIDE - slip_in) * (1 - FEE_PER_SIDE - slip_out)
    return (size_bnb * n - size_bnb - GAS_RT_BNB) * BNB_USD


# ── Sizing ──────────────────────────────────────────────────────────────────

def first_cp(t):
    for cp in CHECKPOINTS:
        if cp >= t: return cp
    return CHECKPOINTS[-1]


def kelly_size_bnb(pair_pf, feat_mult):
    base = SIZE_BNB * min(KELLY_CAP, max(0.5, pair_pf / 2.0))
    return min(MAX_POSITION_BNB, base * feat_mult)


def feature_mult(em, secs_to_kol, kol_name):
    fm = 1.0
    if em is not None and em < FEAT_LOW_EM_USD:
        fm *= FEAT_LOW_EM_MULT
    if kol_name in FEAT_TOP_KOLS:
        fm *= FEAT_TOP_KOL_MULT
    if secs_to_kol is not None and secs_to_kol >= FEAT_MIN_SECS:
        fm *= FEAT_SECS_MULT
    return min(FEAT_MULT_MAX, max(FEAT_MULT_MIN, fm))


# ── Trade simulator (no look-ahead) ─────────────────────────────────────────

def simulate(d, pair_pf, design_size=None):
    """Returns (pnl_usd, exit_reason) or (None, skip_reason).
    If design_size given, size = design_size (used for pair PF discovery).
    Else size = Kelly × feature multiplier (live config)."""
    secs = d["secs_to_kol"]
    if secs is None or secs > KOL_MAX_T_SEC:
        return None, "no_kol"
    if d["kol_name"] in LOSS_KOLS:
        return None, "kol_drop"

    entry_t = first_cp(secs + POLL_DELAY_S)
    em = d.get(f"m{entry_t}")
    if em is None or em <= 0:
        return None, "no_em"

    # Position size
    if design_size is not None:
        sz = design_size
    else:
        fm = feature_mult(em, secs, d["kol_name"])
        sz = kelly_size_bnb(pair_pf, fm)

    # Hold simulation (only checkpoints after entry, ≤30s hold)
    running_max = em
    last        = em
    exit_, reason = None, "timeout"
    for cp in CHECKPOINTS:
        if cp <= entry_t: continue
        if cp > entry_t + HOLD_MAX_S:
            exit_, reason = last, "timeout"; break
        mt = d.get(f"m{cp}")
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

    return pnl_usd(em, exit_, sz), reason


# ── Pair discovery (rolling window, strict < eval week) ─────────────────────

def discover_pairs(client, eval_week, lookback_weeks):
    """Return {(dev, kol): pair_pf} qualifying pairs from weeks before eval_week.
    Pairs are scored at PAIR_DESIGN_SIZE = 0.07 BNB. Strict `week < eval_week`."""
    yr, wk = eval_week.split("-W"); yr, wk = int(yr), int(wk)
    target_wk = max(1, wk - lookback_weeks)
    target_yr = yr
    if target_wk < 1:
        target_yr -= 1; target_wk += 52
    cutoff = f"{target_yr}-W{target_wk:02d}"
    rows = client.query(f"""
        SELECT dev_name, first_kol_name, secs_to_kol, entry_mcap_usd,
               mcap_t5s_usd,  mcap_t10s_usd, mcap_t15s_usd,
               mcap_t30s_usd, mcap_t45s_usd, mcap_t60s_usd, mcap_t120s_usd
        FROM weekly_tokens
        WHERE has_kol=1 AND first_kol_name IS NOT NULL
          AND week >= '{cutoff}' AND week < '{eval_week}'
    """).result_rows
    by_pair = defaultdict(list)
    for r in rows:
        d = {
            "dev_name": r[0], "kol_name": r[1],
            "secs_to_kol": float(r[2]) if r[2] is not None else None,
            "m5":   float(r[4])  if r[4]  else None,
            "m10":  float(r[5])  if r[5]  else None,
            "m15":  float(r[6])  if r[6]  else None,
            "m30":  float(r[7])  if r[7]  else None,
            "m45":  float(r[8])  if r[8]  else None,
            "m60":  float(r[9])  if r[9]  else None,
            "m120": float(r[10]) if r[10] else None,
        }
        p, _ = simulate(d, pair_pf=1.0, design_size=PAIR_DESIGN_SIZE)
        if p is not None:
            by_pair[(d["dev_name"], d["kol_name"])].append(p)
    active = {}
    for (dev, kol), ps in by_pair.items():
        if len(ps) < PAIR_MIN_TRADES: continue
        wins   = [p for p in ps if p > 0]
        losses = [p for p in ps if p < 0]
        pf = sum(wins) / -sum(losses) if losses else 999.0
        total = sum(ps)
        if pf >= PAIR_MIN_PF and total > 0:
            active[(dev, kol)] = pf
    return active, cutoff


def fetch_eval_rows(client, eval_week):
    rows = client.query(f"""
        SELECT dev_name, first_kol_name, secs_to_kol,
               mcap_t5s_usd,  mcap_t10s_usd, mcap_t15s_usd,
               mcap_t30s_usd, mcap_t45s_usd, mcap_t60s_usd, mcap_t120s_usd
        FROM weekly_tokens
        WHERE has_kol=1 AND first_kol_name IS NOT NULL AND week = '{eval_week}'
    """).result_rows
    out = []
    for r in rows:
        out.append({
            "dev_name": r[0], "kol_name": r[1],
            "secs_to_kol": float(r[2]) if r[2] is not None else None,
            "m5":   float(r[3])  if r[3]  else None,
            "m10":  float(r[4])  if r[4]  else None,
            "m15":  float(r[5])  if r[5]  else None,
            "m30":  float(r[6])  if r[6]  else None,
            "m45":  float(r[7])  if r[7]  else None,
            "m60":  float(r[8])  if r[8]  else None,
            "m120": float(r[9])  if r[9]  else None,
        })
    return out


# ── Main ────────────────────────────────────────────────────────────────────

def main():
    client = get_client()
    weeks = [r[0] for r in client.query(
        "SELECT DISTINCT week FROM weekly_tokens WHERE has_kol=1 ORDER BY week"
    ).result_rows]
    if not weeks:
        print("no weeks found"); return

    print("="*82)
    print(f"  Walk-forward W01..W17  ·  current live strategy (S3 + cap + WSS-honest)")
    print("="*82)
    print(f"  Costs:  fee 1%/side  ·  slip = size/V_bnb (per-side)  ·  gas $1.86 RT")
    print(f"  Size:   base {SIZE_BNB} BNB  ·  Kelly cap {KELLY_CAP}×  ·  feat cap {FEAT_MULT_MAX}×  ·  hard cap {MAX_POSITION_BNB} BNB")
    print(f"  Gates:  KOL ≤ {KOL_MAX_T_SEC}s · drop {sorted(LOSS_KOLS)} · golden pair PF≥{PAIR_MIN_PF} n≥{PAIR_MIN_TRADES}")
    print(f"  Exit:   SL {SL_PCT*100:.0f}% · TP {TP_X}× · trail {TRAIL_PCT*100:.0f}% (after +20%) · timeout {HOLD_MAX_S}s")
    print(f"  Mults:  em<${FEAT_LOW_EM_USD:.0f} ×{FEAT_LOW_EM_MULT}  ·  KOL∈{sorted(FEAT_TOP_KOLS)} ×{FEAT_TOP_KOL_MULT}  ·  secs≥{FEAT_MIN_SECS} ×{FEAT_SECS_MULT}")
    print(f"  Lookback for pair discovery: rolling, capped at {LOOKBACK_WEEKS_MAX} weeks (expanding for first 6 weeks)")
    print("="*82)
    print()
    print(f"  {'week':<10} {'lookback':<14} {'pairs':>5} {'tokens':>6} {'trades':>6} {'win%':>5} "
          f"{'pf':>5} {'$total':>10} {'$/day':>9}  exit_breakdown")
    print("  " + "-"*120)

    cum_total = 0.0
    cum_trades = 0
    cum_wins = 0
    week_summary = []

    for w in weeks:
        # how many prior weeks exist
        wk_idx = weeks.index(w)
        lookback_w = min(LOOKBACK_WEEKS_MAX, wk_idx)
        if lookback_w == 0:
            print(f"  {w:<10} {'(no prior)':<14} {'-':>5} {'-':>6} {'-':>6} {'-':>5} {'-':>5} {'$0':>10} {'$0':>9}  -")
            week_summary.append((w, 0, 0.0, 0, 0))
            continue

        active, cutoff = discover_pairs(client, w, lookback_w)
        rows = fetch_eval_rows(client, w)

        n = wins = 0
        wp_total = 0.0
        exit_counts = defaultdict(int)
        for r in rows:
            key = (r["dev_name"], r["kol_name"])
            if key not in active: continue
            pair_pf = active[key]
            p, reason = simulate(r, pair_pf)
            if p is None:
                exit_counts[f"skip:{reason}"] += 1
                continue
            n += 1
            if p > 0: wins += 1
            wp_total += p
            exit_counts[reason] += 1

        wins_only = wins
        win_pct = (100 * wins / n) if n > 0 else 0.0
        # PF for this week
        wlist = []
        llist = []
        for r in rows:
            key = (r["dev_name"], r["kol_name"])
            if key not in active: continue
            p, _ = simulate(r, active[key])
            if p is None: continue
            (wlist if p > 0 else llist).append(p)
        pf = sum(wlist) / -sum(llist) if llist and sum(llist) < 0 else (999.0 if wlist else 0.0)

        cum_total += wp_total
        cum_trades += n
        cum_wins += wins
        ex_str = " ".join(f"{k}={v}" for k, v in sorted(exit_counts.items()) if not k.startswith("skip:"))[:60]
        lookback_label = f"W{int(cutoff.split('-W')[1]):02d}..W{int(w.split('-W')[1])-1:02d}"
        print(f"  {w:<10} {lookback_label:<14} {len(active):>5} {len(rows):>6} {n:>6} "
              f"{win_pct:>4.1f}% {pf:>5.2f} ${wp_total:>+8,.0f} ${wp_total/7:>+7,.0f}  {ex_str}")
        week_summary.append((w, n, wp_total, wins, len(rows)))

    n_days = sum(7 for w, _, _, _, _ in week_summary if _ != 0)  # only weeks with trades
    actual_eval_weeks = sum(1 for _, n, _, _, _ in week_summary if n > 0)
    cum_pf = (
        sum(p for w, n, t, wins, tot in week_summary if t > 0)
        / max(1, -sum(p for w, n, t, wins, tot in week_summary if t < 0))
    ) if any(t < 0 for _, n, t, _, _ in week_summary) else 999.0

    print("  " + "-"*120)
    cum_win_pct = 100 * cum_wins / max(1, cum_trades)
    overall_days = 17 * 7
    print(f"  ALL 17 WEEKS:  trades={cum_trades}  wins={cum_wins} ({cum_win_pct:.1f}%)  "
          f"total=${cum_total:+,.0f}  ≈${cum_total/overall_days:+,.0f}/day "
          f"(across {actual_eval_weeks} actively-traded weeks)")
    print()
    print(f"  Profitable weeks:  {sum(1 for _,_,t,_,_ in week_summary if t>0)} / {actual_eval_weeks}")
    print(f"  Best week:         {max(week_summary, key=lambda x: x[2])[0]} = ${max(week_summary, key=lambda x: x[2])[2]:+,.0f}")
    profit_only = [x for x in week_summary if x[1] > 0]
    if profit_only:
        worst = min(profit_only, key=lambda x: x[2])
        print(f"  Worst week:        {worst[0]} = ${worst[2]:+,.0f} (n={worst[1]})")
    print()
    print(f"  Steady-state (W07..W17, full 6w lookback):")
    ss = [x for x in week_summary if x[0] >= "2026-W07"]
    ss_total = sum(x[2] for x in ss)
    ss_trades = sum(x[1] for x in ss)
    ss_wins = sum(x[3] for x in ss)
    print(f"    trades={ss_trades}  win={100*ss_wins/max(1,ss_trades):.1f}%  "
          f"total=${ss_total:+,.0f}  ${ss_total/(11*7):+,.1f}/day")


if __name__ == "__main__":
    main()
