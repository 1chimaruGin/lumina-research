#!/usr/bin/env python3
"""
d_adaptive_exit.py — adaptive exit policies on the cached 30-day D data.

Compares fixed TP/SL (baseline) vs adaptive strategies:

  1. TRAIL_FROM_PEAK
     - hard floor: SL_hard (e.g. -30%)
     - if peak reaches entry × (1 + arm), switch to trailing:
         exit when current <= peak × (1 - trail_pct)
     - no fixed TP — let winners run
     - Grid: arm ∈ {0.1, 0.2, 0.3, 0.4, 0.5, 0.75, 1.0}, trail ∈ {0.1, 0.15, 0.2, 0.25, 0.3, 0.4}

  2. TIME_DECAY_TP
     - TP decays linearly from +200% at t=0 to +5% at t=200 blocks
     - SL stays at -30%
     - Idea: be greedy early when token still pumping, accept smaller wins later

  3. MOMENTUM_REVERSE
     - Track running average mcap (last 5 events)
     - Exit when mcap drops below running avg AND we're already in profit
     - Hard SL -30%

  4. PERCENT_OF_PEAK
     - Exit when current mcap drops below X% of peak (no arm threshold)
     - Hard SL -30%

All variants share: skip_blocks=0 (no fake skip window), max hold 200 blocks,
0.03 BNB position, 1% fee/side + slip + 1 gwei gas.

Reads cache produced by d_last7d_grid.py (last-30-days, 414 buys).
"""
import json, sys
from pathlib import Path
from collections import defaultdict
from statistics import mean

BNB_USD = 640.0
SIZE_BNB = 0.03
FEE_PER_SIDE = 0.01
GAS_BNB = 0.00056
TOTAL_SUPPLY = 1_000_000_000
MAX_HOLD_BLK = 200

CACHE = Path("/home/kyi/LuminaV2/onchain/research/2026-05-13_d_last30d_cache.json")
OUT_MD = Path("/home/kyi/LuminaV2/onchain/research/2026-05-13_d_adaptive_exit.md")


def mcap(qi, to):
    if not to or to == 0: return 0
    return (float(qi) / float(to)) * TOTAL_SUPPLY * BNB_USD


def slip(s, m):
    if m <= 0: return 0.5
    return min(0.5, s / (m / BNB_USD))


def pnl_copy(em, ex):
    if em <= 0 or ex <= 0: return 0.0
    si, so = slip(SIZE_BNB, em), slip(SIZE_BNB, ex)
    g = ex / em
    net = g * (1 - FEE_PER_SIDE - si) * (1 - FEE_PER_SIDE - so)
    return (SIZE_BNB * net - SIZE_BNB - GAS_BNB) * BNB_USD


def sim_fixed_tpsl(events, em, tp, sl):
    sl_thresh = em * (1 - sl)
    tp_thresh = em * (1 + tp)
    last = em
    for e in events:
        m = mcap(e["quote_in"], e["tokens_out"])
        if m <= 0: continue
        if m > em * 50 and e["quote_in"] < 1e15: continue
        last = m
        if m <= sl_thresh:
            return pnl_copy(em, m), "sl"
        if m >= tp_thresh:
            return pnl_copy(em, tp_thresh), "tp"
    return pnl_copy(em, last), "end"


def sim_trail_from_peak(events, em, arm, trail, hard_sl):
    """
    - Hard SL at em*(1-hard_sl) until armed
    - Arms when peak >= em*(1+arm)
    - After arm, exit when current <= peak*(1-trail)
    - Hard SL still active as floor (in case arm fires then crashes through SL)
    """
    sl_thresh = em * (1 - hard_sl)
    arm_thresh = em * (1 + arm)
    armed = False
    peak = em
    last = em
    for e in events:
        m = mcap(e["quote_in"], e["tokens_out"])
        if m <= 0: continue
        if m > em * 50 and e["quote_in"] < 1e15: continue
        last = m
        if m > peak: peak = m
        if not armed and peak >= arm_thresh:
            armed = True
        if m <= sl_thresh:
            return pnl_copy(em, m), "sl"
        if armed and m <= peak * (1 - trail):
            return pnl_copy(em, m), "trail"
    return pnl_copy(em, last), "end"


def sim_percent_of_peak(events, em, pct_of_peak, hard_sl):
    """Exit when m drops below peak * pct_of_peak (default 0.70 = -30% from peak)."""
    sl_thresh = em * (1 - hard_sl)
    peak = em
    last = em
    for e in events:
        m = mcap(e["quote_in"], e["tokens_out"])
        if m <= 0: continue
        if m > em * 50 and e["quote_in"] < 1e15: continue
        last = m
        if m > peak: peak = m
        if m <= sl_thresh:
            return pnl_copy(em, m), "sl"
        if m < peak * pct_of_peak and peak > em:  # only after token moved up at all
            return pnl_copy(em, m), "peak_drop"
    return pnl_copy(em, last), "end"


def sim_time_decay(events, em, tp_start, tp_end, sl, max_blk=200):
    """TP threshold linearly decreases from tp_start at offset 0 to tp_end at max_blk."""
    sl_thresh = em * (1 - sl)
    entry_block = None
    last = em
    for e in events:
        m = mcap(e["quote_in"], e["tokens_out"])
        if m <= 0: continue
        if m > em * 50 and e["quote_in"] < 1e15: continue
        if entry_block is None: entry_block = e["block"]
        offset = e["block"] - entry_block
        # Linear decay: tp_thresh shrinks over time
        ratio = min(1.0, offset / max_blk)
        tp_pct = tp_start * (1 - ratio) + tp_end * ratio
        tp_thresh = em * (1 + tp_pct)
        last = m
        if m <= sl_thresh:
            return pnl_copy(em, m), "sl"
        if m >= tp_thresh:
            return pnl_copy(em, tp_thresh), "tp_decay"
    return pnl_copy(em, last), "end"


def aggregate(results, name):
    n = len(results)
    if n == 0: return None
    total = sum(p for p, _ in results)
    wins = sum(1 for p, _ in results if p > 0)
    reasons = defaultdict(int)
    for _, r in results: reasons[r] += 1
    return {
        "name": name, "n": n,
        "total": total, "per_trade": total/n,
        "win_pct": 100*wins/n,
        "reasons": dict(reasons),
    }


def main():
    data = json.loads(CACHE.read_text())
    print(f"Loaded {len(data)} D buys from cache")

    # Build trade list
    trades = []
    for d in data:
        d_block = d["d_block"]
        plus1 = next((e for e in d["events"] if e["block"] > d_block), None)
        if not plus1: continue
        entry_block = plus1["block"]
        em = mcap(plus1["quote_in"], plus1["tokens_out"])
        if em <= 0: continue
        post = [e for e in d["events"]
                if e["block"] > entry_block
                and e["block"] - entry_block <= MAX_HOLD_BLK]
        trades.append({"em": em, "events": post})
    print(f"Simulatable trades: {len(trades)}")

    results_summary = []

    # ── 1. Baseline: best fixed TP/SL from 30d grid ─────────────────
    for label, tp, sl in [
        ("FIXED  TP+20% SL-30%", 0.20, 0.30),
        ("FIXED  TP+25% SL-30%", 0.25, 0.30),
        ("FIXED  TP+50% SL-30%", 0.50, 0.30),
        ("FIXED  TP+500% SL-10%", 5.00, 0.10),
    ]:
        results = [sim_fixed_tpsl(t["events"], t["em"], tp, sl) for t in trades]
        s = aggregate(results, label)
        results_summary.append(s)

    # ── 2. TRAIL_FROM_PEAK grid ─────────────────────────────────────
    HARD_SL = 0.30
    for arm in [0.15, 0.20, 0.30, 0.40, 0.50, 0.75, 1.00, 1.50]:
        for trail in [0.10, 0.15, 0.20, 0.25, 0.30, 0.40]:
            results = [sim_trail_from_peak(t["events"], t["em"], arm, trail, HARD_SL)
                       for t in trades]
            s = aggregate(results,
                          f"TRAIL  arm=+{int(arm*100)}% trail={int(trail*100)}%")
            results_summary.append(s)

    # ── 3. PERCENT_OF_PEAK ───────────────────────────────────────────
    for pop in [0.50, 0.60, 0.70, 0.75, 0.80, 0.85, 0.90]:
        results = [sim_percent_of_peak(t["events"], t["em"], pop, HARD_SL)
                   for t in trades]
        s = aggregate(results, f"PEAK_DROP  exit<{int(pop*100)}% of peak")
        results_summary.append(s)

    # ── 4. TIME_DECAY ────────────────────────────────────────────────
    for ts, te in [(2.0, 0.10), (1.0, 0.05), (0.50, 0.05),
                   (2.0, 0.20), (1.5, 0.15)]:
        results = [sim_time_decay(t["events"], t["em"], ts, te, HARD_SL)
                   for t in trades]
        s = aggregate(results,
                      f"TIME_DECAY  TP {int(ts*100)}%→{int(te*100)}% over 200blk")
        results_summary.append(s)

    # Rankings
    by_per_trade = sorted(results_summary, key=lambda s: -s["per_trade"])
    by_winrate = sorted([s for s in results_summary if s["per_trade"] > 0],
                        key=lambda s: -s["win_pct"])

    # Output
    md = ["# D 30-day adaptive-exit comparison — 2026-05-13\n"]
    md.append(f"Sample: **{len(trades)} D buys ≥ $400 over last 30 days**\n")
    md.append(f"Each variant simulated on the same {len(trades)} trades; "
              f"0.03 BNB position, 1% fee/side + slip + 1 gwei gas.\n")

    md.append("## Top 15 strategies by $/trade\n")
    md.append("| Rank | Strategy | $/trade | Win % | Total | $/day | Exit dist |")
    md.append("|---|---|---|---|---|---|---|")
    for i, s in enumerate(by_per_trade[:15], 1):
        rs = " ".join(f"{k}:{v}" for k, v in sorted(s['reasons'].items(),
                                                     key=lambda x: -x[1]))
        md.append(f"| {i} | {s['name']} | **${s['per_trade']:+.2f}** | "
                  f"{s['win_pct']:.1f}% | ${s['total']:+,.0f} | "
                  f"${s['total']/30:+.2f} | {rs} |")
    md.append("")

    md.append("## Top 15 strategies by win % (positive-EV only)\n")
    md.append("| Rank | Strategy | Win % | $/trade | Total | $/day | Exit dist |")
    md.append("|---|---|---|---|---|---|---|")
    for i, s in enumerate(by_winrate[:15], 1):
        rs = " ".join(f"{k}:{v}" for k, v in sorted(s['reasons'].items(),
                                                     key=lambda x: -x[1]))
        md.append(f"| {i} | {s['name']} | **{s['win_pct']:.1f}%** | "
                  f"${s['per_trade']:+.2f} | ${s['total']:+,.0f} | "
                  f"${s['total']/30:+.2f} | {rs} |")
    md.append("")

    # All trailing-stop heatmap (arm × trail)
    md.append("## TRAIL_FROM_PEAK heatmap — $/trade\n")
    md.append("| arm \\ trail | 10% | 15% | 20% | 25% | 30% | 40% |")
    md.append("|---|---|---|---|---|---|---|")
    by_at = {(s["name"]): s for s in results_summary if s["name"].startswith("TRAIL")}
    for arm in [0.15, 0.20, 0.30, 0.40, 0.50, 0.75, 1.00, 1.50]:
        row = [f"arm=+{int(arm*100)}%"]
        for trail in [0.10, 0.15, 0.20, 0.25, 0.30, 0.40]:
            key = f"TRAIL  arm=+{int(arm*100)}% trail={int(trail*100)}%"
            s = by_at.get(key)
            row.append(f"${s['per_trade']:+.2f}" if s else "—")
        md.append("| " + " | ".join(row) + " |")
    md.append("")

    md.append("## TRAIL_FROM_PEAK heatmap — win %\n")
    md.append("| arm \\ trail | 10% | 15% | 20% | 25% | 30% | 40% |")
    md.append("|---|---|---|---|---|---|---|")
    for arm in [0.15, 0.20, 0.30, 0.40, 0.50, 0.75, 1.00, 1.50]:
        row = [f"arm=+{int(arm*100)}%"]
        for trail in [0.10, 0.15, 0.20, 0.25, 0.30, 0.40]:
            key = f"TRAIL  arm=+{int(arm*100)}% trail={int(trail*100)}%"
            s = by_at.get(key)
            row.append(f"{s['win_pct']:.0f}%" if s else "—")
        md.append("| " + " | ".join(row) + " |")
    md.append("")

    OUT_MD.write_text("\n".join(md))
    print(f"Wrote {OUT_MD}\n")

    print("=== Top 5 by $/trade ===")
    for i, s in enumerate(by_per_trade[:5], 1):
        print(f"  {i}. {s['name']:<45}  ${s['per_trade']:+.2f}/trade  "
              f"{s['win_pct']:.0f}% win  ${s['total']:+,.0f} total  "
              f"${s['total']/30:+.2f}/day")
    print("\n=== Top 5 by win % (positive EV) ===")
    for i, s in enumerate(by_winrate[:5], 1):
        print(f"  {i}. {s['name']:<45}  {s['win_pct']:.0f}% win  "
              f"${s['per_trade']:+.2f}/trade  ${s['total']:+,.0f} total")


if __name__ == "__main__":
    main()
