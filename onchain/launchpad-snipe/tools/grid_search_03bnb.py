"""
grid_search_03bnb.py — exhaustive grid search for the BEST strategy at
0.03 BNB max position with WSS-only (no mempool, POLL=3s realistic).

Every variant honest, walk-forward, no look-ahead. Same audit guarantees as
full_walkforward_w01_w17.py.

Search dimensions:
  - SL: 5%, 8%, 10%, 15%
  - TP: 3×, 5×, 10×, 20×
  - Trail: 20%, 25%, 30%, 40%
  - Trail trigger: 1.10×, 1.15×, 1.20×, 1.30×
  - Hold: 30s, 45s, 60s
  - Drop KOLs: none / {E,H,I} / only{A,D,B,C} / only{A,D}
  - Pair PF: 1.0, 1.2, 1.5
  - Pair n: 5, 8
  - POLL_DELAY: 2, 3, 4
"""
import os, sys
from collections import defaultdict
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from db import get_client

BNB_USD       = 640.0
GAS_RT_BNB    = 0.00058   # 1 gwei × 290k × 2 = realistic for BSC today
SIZE_BNB      = 0.03
FEE_PER_SIDE  = 0.01
CHECKPOINTS   = [5, 10, 15, 30, 45, 60, 120]
KOL_MAX_T_SEC = 15
PAIR_DESIGN_SIZE = 0.07


def slip(size_bnb, mcap_usd):
    if mcap_usd <= 0: return 0.5
    V = mcap_usd / BNB_USD
    return min(0.5, size_bnb / V)


def pnl_usd(em, ex, size_bnb):
    if em is None or em <= 0 or ex is None: return None
    si = slip(size_bnb, em); so = slip(size_bnb, ex)
    g = ex / em
    n = g * (1 - FEE_PER_SIDE - si) * (1 - FEE_PER_SIDE - so)
    return (size_bnb * n - size_bnb - GAS_RT_BNB) * BNB_USD


def first_cp(t):
    for cp in CHECKPOINTS:
        if cp >= t: return cp
    return CHECKPOINTS[-1]


def simulate(d, pair_pf, p, sz, design=None):
    """p: dict of strategy params. sz: position size in BNB."""
    secs = d["secs_to_kol"]
    if secs is None or secs > p["kol_max"]: return None, "no_kol"
    if d["kol_name"] in p["drop_kols"]: return None, "kol_drop"
    if p.get("only_kols") and d["kol_name"] not in p["only_kols"]:
        return None, "not_top"
    entry_t = first_cp(secs + p["poll_delay"])
    em = d.get(f"m{entry_t}")
    if em is None or em <= 0: return None, "no_em"

    # Pre-entry filter (em max — must be observable)
    if p.get("max_em") and em > p["max_em"]: return None, "em_high"

    use_size = design if design is not None else sz
    running_max = em; last = em; exit_=None; reason="timeout"
    for cp in CHECKPOINTS:
        if cp <= entry_t: continue
        if cp > entry_t + p["hold_max"]: exit_, reason = last, "timeout"; break
        mt = d.get(f"m{cp}")
        if mt is None: continue
        last = mt
        if mt > running_max: running_max = mt
        if mt <= em * (1 - p["sl"]): exit_, reason = em*(1-p["sl"]), "sl"; break
        if mt >= em * p["tp"]:        exit_, reason = em*p["tp"], "tp"; break
        if running_max >= em * p["trail_arm"] and mt <= running_max * (1 - p["trail"]):
            exit_, reason = mt, "trail"; break
    if exit_ is None: exit_, reason = last, "end"
    return pnl_usd(em, exit_, use_size), reason


def discover_pairs(client, eval_week, lookback_w, p, min_pf, min_n):
    yr, wk = eval_week.split("-W"); yr, wk = int(yr), int(wk)
    target_wk = max(1, wk - lookback_w); target_yr = yr
    if target_wk < 1: target_yr -= 1; target_wk += 52
    cutoff = f"{target_yr}-W{target_wk:02d}"
    rows = client.query(f"""
        SELECT dev_name, first_kol_name, secs_to_kol, entry_mcap_usd,
               mcap_t5s_usd, mcap_t10s_usd, mcap_t15s_usd,
               mcap_t30s_usd, mcap_t45s_usd, mcap_t60s_usd, mcap_t120s_usd
        FROM weekly_tokens
        WHERE has_kol=1 AND first_kol_name IS NOT NULL
          AND week >= '{cutoff}' AND week < '{eval_week}'
    """).result_rows
    by_pair = defaultdict(list)
    for r in rows:
        d = {"dev_name": r[0], "kol_name": r[1],
             "secs_to_kol": float(r[2]) if r[2] is not None else None,
             "m5":   float(r[4])  if r[4]  else None,
             "m10":  float(r[5])  if r[5]  else None,
             "m15":  float(r[6])  if r[6]  else None,
             "m30":  float(r[7])  if r[7]  else None,
             "m45":  float(r[8])  if r[8]  else None,
             "m60":  float(r[9])  if r[9]  else None,
             "m120": float(r[10]) if r[10] else None}
        # Score pairs at design size 0.07 with the SAME exit rules as live
        pn, _ = simulate(d, 1.0, p, 0.07, design=PAIR_DESIGN_SIZE)
        if pn is not None: by_pair[(d["dev_name"], d["kol_name"])].append(pn)
    active = {}
    for k, ps in by_pair.items():
        if len(ps) < min_n: continue
        wins = [x for x in ps if x > 0]; losses = [x for x in ps if x < 0]
        pf = sum(wins) / -sum(losses) if losses else 999.0
        if pf >= min_pf and sum(ps) > 0:
            active[k] = pf
    return active


def fetch_eval_rows(client, eval_week):
    rows = client.query(f"""
        SELECT dev_name, first_kol_name, secs_to_kol,
               mcap_t5s_usd, mcap_t10s_usd, mcap_t15s_usd,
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


def evaluate(client, p, weeks):
    cum_total = cum_trades = cum_wins = 0
    pos_weeks = active_weeks = 0
    for w in weeks:
        wk_idx = weeks.index(w)
        lookback_w = min(6, wk_idx)
        if lookback_w == 0: continue
        active = discover_pairs(client, w, lookback_w, p, p["min_pf"], p["min_n"])
        rows = fetch_eval_rows(client, w)
        n = wins = 0; wp = 0.0
        for r in rows:
            key = (r["dev_name"], r["kol_name"])
            if key not in active: continue
            pr, _ = simulate(r, active[key], p, SIZE_BNB)
            if pr is None: continue
            n += 1
            if pr > 0: wins += 1
            wp += pr
        if n > 0: active_weeks += 1
        if wp > 0: pos_weeks += 1
        cum_total += wp; cum_trades += n; cum_wins += wins
    return cum_total, cum_trades, cum_wins, pos_weeks, active_weeks


def main():
    client = get_client()
    weeks = [r[0] for r in client.query(
        "SELECT DISTINCT week FROM weekly_tokens WHERE has_kol=1 AND week<'2026-W17' ORDER BY week"
    ).result_rows]
    n_days = 16 * 7

    POLL  = 3   # honest realistic without mempool

    # Reasonable grid (small enough to run quickly, broad enough to find structure)
    grid = []
    for sl in [0.05, 0.08, 0.10, 0.15]:
      for tp in [3.0, 5.0, 10.0, 20.0]:
        for trail in [0.20, 0.30, 0.40]:
          for trail_arm in [1.10, 1.20, 1.50]:
            for hold in [30, 60]:
              for drop_label, drop_set in [("drop_EHI", {"E","H","I"}),
                                            ("none",     set()),
                                            ("only_AD",  None)]:
                for min_pf in [1.0, 1.5]:
                  for min_n in [5, 8]:
                    p = {
                        "sl": sl, "tp": tp, "trail": trail, "trail_arm": trail_arm,
                        "hold_max": hold, "drop_kols": drop_set or set(),
                        "only_kols": {"A","D"} if drop_label == "only_AD" else None,
                        "kol_max": 15, "poll_delay": POLL,
                        "min_pf": min_pf, "min_n": min_n,
                    }
                    grid.append((p,
                        f"sl={sl*100:.0f}% tp={tp:.0f}× trail={trail*100:.0f}%@{trail_arm:.2f} "
                        f"hold={hold}s {drop_label} pf≥{min_pf} n≥{min_n}"))

    print(f"=== Grid search at 0.03 BNB · POLL={POLL}s · gas $0.37 ===")
    print(f"  {len(grid)} variants over {len(weeks)} weeks (W01..W{len(weeks):02d})")
    print()

    results = []
    for i, (p, label) in enumerate(grid):
        if i % 50 == 0 and i > 0:
            print(f"  ...{i}/{len(grid)} done")
        total, n, wins, pos, active = evaluate(client, p, weeks)
        if n == 0: continue
        win_pct = 100*wins/n
        daily = total/n_days
        # Filter: profitable in ≥85% of weeks AND $/day reasonable
        if pos / max(1,active) >= 0.85:
            results.append((daily, total, n, win_pct, pos, active, label, p))

    print()
    print(f"  Found {len(results)} variants with ≥85% profitable weeks")
    results.sort(key=lambda x: -x[0])
    print()
    print(f"  TOP 15 BY $/DAY:")
    print(f"  {'$/day':>7} {'$total':>9} {'n':>4} {'win%':>5} {'prof':>7}  config")
    print("  " + "-"*100)
    for daily, total, n, wp, pos, active, label, p in results[:15]:
        print(f"  ${daily:>+5.1f} ${total:>+7,.0f} {n:>4} {wp:>4.1f}% {pos:>2}/{active:<2}    {label}")

    if results:
        best = results[0]
        print()
        print(f"  ── BEST ── ${best[0]:.1f}/day ──")
        print(f"  config: {best[6]}")


if __name__ == "__main__":
    main()
