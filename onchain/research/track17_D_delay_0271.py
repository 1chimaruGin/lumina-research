#!/usr/bin/env python3
"""
track17_D_delay_0271.py — re-simulate D-copy at 0.0271 BNB sizing for
delays +0, +1, +5 blocks. Uses cached raw events from track16
(research/2026-05-31_D_raw_events.pkl) — no re-scanning.

+0 = same-block entry (first event in D's buy block with log_index > D's
     log_index). Realistic upper-bound for a same-block copy via private
     mempool / bundle.
+1 = next-block entry  (best realistic public-mempool case)
+5 = 5-block delay     (slow path)

Outputs:
  research/2026-06-01_D_delay_0271.csv
  research/2026-06-01_D_delay_0271.md
"""
import csv, pickle
from collections import defaultdict
from pathlib import Path

CACHE_PKL = Path("/home/kyi/LuminaV2/onchain/research/2026-05-31_D_raw_events.pkl")
OUT_CSV   = Path("/home/kyi/LuminaV2/onchain/research/2026-06-01_D_delay_0271.csv")
OUT_MD    = Path("/home/kyi/LuminaV2/onchain/research/2026-06-01_D_delay_0271.md")

# Economics
BNB_USD            = 640.0
TOTAL_SUPPLY       = 1_000_000_000
POS_SIZE_BNB       = 0.0271        # ← user's exact size
FEE_PER_SIDE       = 0.01
GAS_BNB            = 0.00056
MIN_ENTRY_MCAP_USD = 2_000.0

# Adaptive trail
ARM_PCT     = 0.20
TRAIL_PCT   = 0.10
HARD_SL_PCT = 0.30
WIN_HOLD    = 4_000

BNB_MAX_REASONABLE  = 0.05
USD1_MIN_REASONABLE = 100.0

BLOCKS_DAY = 192_000
BLOCKS_WIN = 29 * BLOCKS_DAY

DELAYS = [0, 1, 5]

# ── helpers ──────────────────────────────────────────────────────────────
def mcap_usd(qi, to, is_bnb):
    if to <= 0: return 0.0
    m = (qi / to) * TOTAL_SUPPLY
    return m * BNB_USD if is_bnb else m

def detect_is_bnb(events):
    vals = [e["qi"]/1e18 for e in events if e["qi"] > 0]
    if not vals: return True
    if min(vals) <= BNB_MAX_REASONABLE: return True
    if max(vals) >= USD1_MIN_REASONABLE: return False
    return True

def slip(size_bnb, mcap):
    if mcap <= 0: return 0.5
    return min(0.5, size_bnb / (mcap / BNB_USD))

def pnl_usd(entry_mcap, exit_mcap, size_bnb=POS_SIZE_BNB):
    if entry_mcap <= 0 or exit_mcap <= 0 or size_bnb <= 0: return 0.0
    si, so = slip(size_bnb, entry_mcap), slip(size_bnb, exit_mcap)
    g = exit_mcap / entry_mcap
    net = g * (1 - FEE_PER_SIDE - si) * (1 - FEE_PER_SIDE - so)
    return (size_bnb * net - size_bnb - GAS_BNB) * BNB_USD

def sim_mirror_d_sell(post, d_sells, entry_blk, entry_mcap, is_bnb):
    first_d_sell = next((s for s in sorted(d_sells) if s > entry_blk), None)
    last_mcap = entry_mcap
    for ev in post:
        m = mcap_usd(ev["qi"], ev["to"], is_bnb)
        if m <= 0: continue
        if m > entry_mcap * 50 and ev["qi"] < 1e15: continue
        last_mcap = m
        if first_d_sell is not None and ev["blk"] > first_d_sell:
            return pnl_usd(entry_mcap, m), "mirror_d_sell+1"
    return pnl_usd(entry_mcap, last_mcap), \
           ("no_d_sell_timeout" if first_d_sell is None else "d_sell_late_timeout")

def sim_adaptive_trail(post, entry_mcap, is_bnb):
    sl_thresh  = entry_mcap * (1 - HARD_SL_PCT)
    arm_thresh = entry_mcap * (1 + ARM_PCT)
    armed = False; peak = entry_mcap; last_mcap = entry_mcap
    for ev in post:
        m = mcap_usd(ev["qi"], ev["to"], is_bnb)
        if m <= 0: continue
        if m > entry_mcap * 50 and ev["qi"] < 1e15: continue
        last_mcap = m
        if m > peak: peak = m
        if not armed and peak >= arm_thresh: armed = True
        if m <= sl_thresh:                          return pnl_usd(entry_mcap, m), "hard_sl"
        if armed and m <= peak * (1 - TRAIL_PCT):   return pnl_usd(entry_mcap, m), "trail"
    return pnl_usd(entry_mcap, last_mcap), "timeout"

# ── simulate one delay (0 supported) ─────────────────────────────────────
def sim_one_delay(d_buys, all_events, d_sells_by_tok, delay):
    """
    delay == 0: enter at first event in SAME block as D's buy with log_index
                strictly greater than D's log_index (i.e. ordered after D in
                the block).
    delay >= 1: enter at first event with blk >= D_buy_block + delay.
    Both: entry mcap must be ≥ MIN_ENTRY_MCAP_USD; else skip.
    """
    trades = []
    skip_low = 0; skip_no_post = 0
    for b in d_buys:
        tok = b["token"]; bb = b["blk"]; b_logix = b["logix"]
        evs = sorted(all_events.get(tok, []), key=lambda x: (x["blk"], x["logix"]))
        if not evs:
            skip_no_post += 1; continue
        is_bnb = detect_is_bnb(evs)
        entry_ev = None; entry_mcap = 0.0; post = []
        if delay == 0:
            qualified = lambda ev: (ev["blk"] == bb and ev["logix"] > b_logix) or ev["blk"] > bb
        else:
            qualified = lambda ev: ev["blk"] >= bb + delay
        for ev in evs:
            if not qualified(ev): continue
            if ev["blk"] - bb > WIN_HOLD: break
            m = mcap_usd(ev["qi"], ev["to"], is_bnb)
            if entry_ev is None:
                if m >= MIN_ENTRY_MCAP_USD:
                    entry_ev = ev; entry_mcap = m
                else:
                    break
            else:
                post.append(ev)
        if entry_ev is None:
            if not any(qualified(ev) for ev in evs):
                skip_no_post += 1
            else:
                skip_low += 1
            continue
        pnl_m, reason_m = sim_mirror_d_sell(post, d_sells_by_tok.get(tok, []),
                                            entry_ev["blk"], entry_mcap, is_bnb)
        pnl_a, reason_a = sim_adaptive_trail(post, entry_mcap, is_bnb)
        trades.append({
            "token": tok, "d_buy_block": bb, "d_buy_logix": b_logix,
            "entry_block": entry_ev["blk"], "entry_logix": entry_ev["logix"],
            "entry_mcap": round(entry_mcap, 2),
            "pnl_mirror": round(pnl_m, 4), "reason_mirror": reason_m,
            "pnl_adaptive": round(pnl_a, 4), "reason_adaptive": reason_a,
        })
    return trades, skip_low, skip_no_post

# ── main ─────────────────────────────────────────────────────────────────
def main():
    if not CACHE_PKL.exists():
        print(f"ERROR: cache pkl missing at {CACHE_PKL}. Run track16 first."); return
    print(f"[1] loading cached events from {CACHE_PKL}…")
    with open(CACHE_PKL, "rb") as f:
        d_buys, all_events, d_sells_by_tok, cur, fb_a = pickle.load(f)
    print(f"  {len(d_buys)} D buys, {sum(len(v) for v in all_events.values())} events")

    span_days = round(BLOCKS_WIN / BLOCKS_DAY, 1)

    results = {}
    for d in DELAYS:
        trades, skip_low, skip_no_post = sim_one_delay(d_buys, all_events, d_sells_by_tok, d)
        n = len(trades)
        if n == 0:
            results[d] = None; continue
        tot_m = sum(t["pnl_mirror"]   for t in trades)
        tot_a = sum(t["pnl_adaptive"] for t in trades)
        win_m = sum(1 for t in trades if t["pnl_mirror"]   > 0) / n * 100
        win_a = sum(1 for t in trades if t["pnl_adaptive"] > 0) / n * 100
        results[d] = {"n": n, "skip_low": skip_low, "skip_no_post": skip_no_post,
                      "tot_m": tot_m, "tot_a": tot_a,
                      "avg_m": tot_m/n, "avg_a": tot_a/n,
                      "win_m": win_m, "win_a": win_a,
                      "trades": trades}

    print(f"\n=== ENTRY-DELAY SWEEP at {POS_SIZE_BNB} BNB ({span_days}d window) ===")
    print(f"{'delay':>6} {'n':>5} {'skip_lo':>8} {'skip_np':>8}  | {'mir $/tr':>9} {'mir win%':>9} {'mir $/day':>11} | {'adp $/tr':>9} {'adp win%':>9} {'adp $/day':>11}")
    print("-" * 120)
    for d in DELAYS:
        r = results[d]
        if r is None:
            print(f"+{d} (no trades)"); continue
        tag = ("+0 same-blk" if d == 0 else f"+{d}".ljust(11))
        print(f"+{d:<5} {r['n']:>5} {r['skip_low']:>8} {r['skip_no_post']:>8}  | ${r['avg_m']:>7,.2f} {r['win_m']:>8.1f}% ${r['tot_m']/span_days:>9,.2f} | ${r['avg_a']:>7,.2f} {r['win_a']:>8.1f}% ${r['tot_a']/span_days:>9,.2f}")

    # CSV
    with open(OUT_CSV, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["delay","token","d_buy_block","d_buy_logix",
                    "entry_block","entry_logix","entry_mcap",
                    "pnl_mirror_usd","reason_mirror",
                    "pnl_adaptive_usd","reason_adaptive"])
        for d in DELAYS:
            r = results[d]
            if r is None: continue
            for t in r["trades"]:
                w.writerow([d, t["token"], t["d_buy_block"], t["d_buy_logix"],
                            t["entry_block"], t["entry_logix"], t["entry_mcap"],
                            t["pnl_mirror"], t["reason_mirror"],
                            t["pnl_adaptive"], t["reason_adaptive"]])

    # MD
    md = [f"# D-copy backtest @ {POS_SIZE_BNB} BNB sizing (2026-06-01)\n",
          f"Window: {span_days} days. {len(d_buys)} D buys this month.",
          f"Exit strategies: Mirror-D-sell+1blk vs Adaptive-trail (arm+{int(ARM_PCT*100)}%/trail{int(TRAIL_PCT*100)}%/SL-{int(HARD_SL_PCT*100)}%).",
          f"Costs: {int(FEE_PER_SIDE*100)}% fee/side + size-aware slip + {GAS_BNB} BNB gas.\n",
          "## Sizing answer",
          f"User asked: how much BNB per trade? → **{POS_SIZE_BNB} BNB** (= ~${POS_SIZE_BNB*BNB_USD:.2f} per entry).",
          f"At this size, slip on a $10k mcap entry ≈ {slip(POS_SIZE_BNB, 10000)*100:.1f}%; on a $50k mcap entry ≈ {slip(POS_SIZE_BNB, 50000)*100:.1f}%.\n",
          "## Results grid\n",
          "| Entry delay | trades | mirror $/tr | mirror win% | mirror $/day | **adaptive $/tr** | **adaptive win%** | **adaptive $/day** |",
          "|---|---|---|---|---|---|---|---|"]
    label = {0: "+0 (same-block, log_index>D)", 1: "+1 (next block, ideal public mempool)", 5: "+5 (slow)"}
    for d in DELAYS:
        r = results[d]
        if r is None: md.append(f"| **{label.get(d, '+'+str(d))}** | (no trades) |"); continue
        md.append(f"| **{label.get(d, '+'+str(d))}** | {r['n']} | ${r['avg_m']:+.2f} | {r['win_m']:.1f}% | ${r['tot_m']/span_days:+.2f} | **${r['avg_a']:+.2f}** | **{r['win_a']:.1f}%** | **${r['tot_a']/span_days:+.2f}** |")
    md.append("")
    md.append("## What +0 (same-block) means")
    md.append("- We assume our tx lands in the SAME block as D's, but ordered AFTER D's tx (higher log_index).")
    md.append("- This is the best public-data backtest can simulate. Real same-block requires private mempool / bundle / co-location.")
    md.append("- Per memory `[feedback_d_uses_private_rpc]`: D's tx is invisible in public mempool, so retail's MIN realistic delay = +1 block.")
    md.append("- +0 here is an UPPER BOUND — what's POSSIBLE if you have premium infra (bundle service like BlockRazor, validator deal, etc.)\n")
    if results.get(0) and results.get(1):
        r0, r1 = results[0], results[1]
        d0 = r0["tot_a"]/span_days; d1 = r1["tot_a"]/span_days
        delta = d0 - d1
        md.append(f"**+0 vs +1 edge** (adaptive): ${d0:+.2f}/day vs ${d1:+.2f}/day = **${delta:+.2f}/day premium for same-block infra**.")
    OUT_MD.write_text("\n".join(md))
    print(f"\nCSV: {OUT_CSV}\nMD : {OUT_MD}")


if __name__ == "__main__":
    main()
