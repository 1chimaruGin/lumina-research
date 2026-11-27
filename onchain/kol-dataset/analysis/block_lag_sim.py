"""
Simulate: what happens if you enter 1-2 blocks after D?

Four.meme bonding curve context:
- BSC block time ~0.75s (post-2024 upgrade)
- Token creation → D entry: typically 3-10 blocks (~2-8 seconds)
- Price velocity on bonding curve: estimated from entry_mcap vs blocks_after

Approach:
1. Estimate price per block using (entry_mcap - initial_mcap) / blocks_after
   where initial_mcap ≈ $1,500 (four.meme default at ~0% bonding curve)
2. Simulate follower entering at D_entry + 1 block and + 2 blocks
3. Recalculate: new_peak_x, hit rates, P&L degradation
"""
import csv
from collections import defaultdict
from pathlib import Path

ROOT = Path("/home/kyi/LuminaV2")

trades = []
with open(ROOT / "kol-dataset/data/analysis/sniper_D.csv") as f:
    for row in csv.DictReader(f):
        row["peak_x"]       = float(row["peak_x"])
        row["low_x"]        = float(row["low_x"])
        row["entry_mcap"]   = float(row["entry_mcap"])
        row["peak_mcap"]    = float(row["peak_mcap"])
        row["low_mcap"]     = float(row["low_mcap"])
        row["blocks_after"] = int(row["blocks_after"])
        row["multi_kol"]    = row["multi_kol"] == "1"
        for k in ("2x","3x","5x","10x","20x"):
            row[k] = row[k] == "1"
        trades.append(row)

# ── Price velocity estimation ─────────────────────────────────────────────────
# four.meme initial mcap at 0% bonding curve ≈ $1,500
# This is the starting price before any buys
INITIAL_MCAP = 1_500

def price_per_block(t):
    """Estimated price increase per block before D's entry."""
    ba = max(t["blocks_after"], 1)
    return (t["entry_mcap"] - INITIAL_MCAP) / ba

def follower_entry_mcap(t, extra_blocks):
    """Mcap for someone entering extra_blocks after D."""
    ppb = price_per_block(t)
    # After D buys, price accelerates (D's buy adds pressure).
    # Conservative: use same rate as before D's entry.
    return t["entry_mcap"] + ppb * extra_blocks

def simulate(trades, extra_blocks, label=""):
    results = []
    for t in trades:
        f_entry = follower_entry_mcap(t, extra_blocks)
        f_entry = max(f_entry, t["entry_mcap"] * 1.01)  # at minimum 1% higher than D

        peak    = t["peak_mcap"]
        low     = t["low_mcap"]
        f_peak_x = peak / f_entry
        f_low_x  = low  / f_entry

        results.append({
            **t,
            "f_entry":   f_entry,
            "f_peak_x":  f_peak_x,
            "f_low_x":   f_low_x,
            "f_2x":  f_peak_x >= 2.0,
            "f_5x":  f_peak_x >= 5.0,
            "f_10x": f_peak_x >= 10.0,
            "entry_premium": (f_entry / t["entry_mcap"] - 1),
        })
    return results

# ── Run simulations ───────────────────────────────────────────────────────────
base   = trades   # D's own results (0 extra blocks)
lag1   = simulate(trades, 1, "+1 block")
lag2   = simulate(trades, 2, "+2 blocks")

def stats(t_list, peak_x_key="peak_x", x2_key="2x", x5_key="5x", x10_key="10x"):
    n  = len(t_list)
    px = [t[peak_x_key] for t in t_list]
    h2 = sum(1 for t in t_list if t[x2_key])
    h5 = sum(1 for t in t_list if t[x5_key])
    h10= sum(1 for t in t_list if t[x10_key])
    return {
        "n": n,
        "h2": h2, "r2": h2/n,
        "h5": h5, "r5": h5/n,
        "h10": h10, "r10": h10/n,
        "avg_px": sum(px)/n,
        "med_px": sorted(px)[n//2],
    }

def pct(v):  return f"{v:.1%}"
def xf(v):   return f"{v:.2f}x"

# ── PRINT REPORT ──────────────────────────────────────────────────────────────
print("=" * 70)
print("BLOCK LAG SIMULATION — If you enter 1-2 blocks after D")
print("=" * 70)
print()

# Price premium distribution
prems = [r["entry_premium"] for r in lag1]
print(f"Price premium at +1 block (estimated):")
print(f"  Avg: {sum(prems)/len(prems):.1%}  Median: {sorted(prems)[len(prems)//2]:.1%}")
print(f"  Min: {min(prems):.1%}  Max: {max(prems):.1%}")
print()

prems2 = [r["entry_premium"] for r in lag2]
print(f"Price premium at +2 blocks:")
print(f"  Avg: {sum(prems2)/len(prems2):.1%}  Median: {sorted(prems2)[len(prems2)//2]:.1%}")
print()

# Overall comparison
sb = stats(base)
s1 = stats(lag1, "f_peak_x", "f_2x", "f_5x", "f_10x")
s2 = stats(lag2, "f_peak_x", "f_2x", "f_5x", "f_10x")

print(f"{'Scenario':<25} {'2x%':>6} {'5x%':>6} {'10x%':>6} {'Med Peak':>9} {'Avg Peak':>9}")
print("-" * 65)
print(f"{'D (baseline)':25} {pct(sb['r2']):>6} {pct(sb['r5']):>6} {pct(sb['r10']):>6} {xf(sb['med_px']):>9} {xf(sb['avg_px']):>9}")
print(f"{'Follower +1 block':25} {pct(s1['r2']):>6} {pct(s1['r5']):>6} {pct(s1['r10']):>6} {xf(s1['med_px']):>9} {xf(s1['avg_px']):>9}")
print(f"{'Follower +2 blocks':25} {pct(s2['r2']):>6} {pct(s2['r5']):>6} {pct(s2['r10']):>6} {xf(s2['med_px']):>9} {xf(s2['avg_px']):>9}")
print()

# Degradation
print(f"Degradation vs D:")
print(f"  +1 block:  2x loses {sb['r2']-s1['r2']:.1%}  5x loses {sb['r5']-s1['r5']:.1%}  med_peak loses {sb['med_px']-s1['med_px']:.2f}x")
print(f"  +2 blocks: 2x loses {sb['r2']-s2['r2']:.1%}  5x loses {sb['r5']-s2['r5']:.1%}  med_peak loses {sb['med_px']-s2['med_px']:.2f}x")
print()

# ── By D's entry timing ───────────────────────────────────────────────────────
print("=" * 70)
print("BREAKDOWN BY D's ENTRY SPEED")
print("=" * 70)
print()

for label, d_filter in [
    ("D entered 0-3 blocks (fastest)", [t for t in trades if t["blocks_after"] <= 3]),
    ("D entered 4-10 blocks",          [t for t in trades if 4 <= t["blocks_after"] <= 10]),
    ("D entered 11+ blocks",           [t for t in trades if t["blocks_after"] > 10]),
]:
    tokens = [t["token"] for t in d_filter]
    f1 = [r for r in lag1 if r["token"] in tokens]
    f2 = [r for r in lag2 if r["token"] in tokens]
    sd = stats(d_filter)
    s1s = stats(f1, "f_peak_x", "f_2x", "f_5x", "f_10x")
    s2s = stats(f2, "f_peak_x", "f_2x", "f_5x", "f_10x")
    print(f"  {label} (n={len(d_filter)})")
    print(f"    {'D:':20} 2x={pct(sd['r2'])}  5x={pct(sd['r5'])}  med={xf(sd['med_px'])}")
    print(f"    {'+1 block:':20} 2x={pct(s1s['r2'])}  5x={pct(s1s['r5'])}  med={xf(s1s['med_px'])}")
    print(f"    {'+2 blocks:':20} 2x={pct(s2s['r2'])}  5x={pct(s2s['r5'])}  med={xf(s2s['med_px'])}")
    print()

# ── Multi-KOL vs Solo ────────────────────────────────────────────────────────
print("=" * 70)
print("MULTI-KOL vs SOLO — FOLLOWER OUTCOMES")
print("=" * 70)
print()

for label, d_filter in [
    ("Multi-KOL trades", [t for t in trades if t["multi_kol"]]),
    ("Solo D trades",    [t for t in trades if not t["multi_kol"]]),
]:
    tokens = [t["token"] for t in d_filter]
    f1 = [r for r in lag1 if r["token"] in tokens]
    f2 = [r for r in lag2 if r["token"] in tokens]
    sd = stats(d_filter)
    s1s = stats(f1, "f_peak_x", "f_2x", "f_5x", "f_10x")
    s2s = stats(f2, "f_peak_x", "f_2x", "f_5x", "f_10x")
    print(f"  {label} (n={len(d_filter)})")
    print(f"    {'D:':20} 2x={pct(sd['r2'])}  5x={pct(sd['r5'])}  med={xf(sd['med_px'])}")
    print(f"    {'+1 block:':20} 2x={pct(s1s['r2'])}  5x={pct(s1s['r5'])}  med={xf(s1s['med_px'])}")
    print(f"    {'+2 blocks:':20} 2x={pct(s2s['r2'])}  5x={pct(s2s['r5'])}  med={xf(s2s['med_px'])}")
    print()

# ── P&L simulation: fixed position size ──────────────────────────────────────
print("=" * 70)
print("P&L SIMULATION (fixed $100 per trade, sell at first 2x or hold to peak)")
print("=" * 70)
print()

def pnl_sim(results, peak_x_key, x2_key, x5_key, label):
    """Assume: exit at 2x if hit, else exit at peak. Fixed $100 in."""
    total_in = len(results) * 100
    total_out = 0
    wins2 = wins5 = losses = 0
    for r in results:
        px = r[peak_x_key]
        if px >= 2.0:
            total_out += 200   # exit at 2x
            wins2 += 1
            if px >= 5.0: wins5 += 1
        elif px > 1.0:
            total_out += 100 * px  # exit at peak (< 2x)
        else:
            total_out += 100 * px  # loss
            losses += 1
    roi = (total_out - total_in) / total_in
    print(f"  {label}")
    print(f"    Total in: ${total_in:.0f}  Out: ${total_out:.0f}  ROI: {roi:+.1%}")
    print(f"    Wins (2x+): {wins2}  Wins (5x+): {wins5}  Losses: {losses}")
    print()

pnl_sim(base,  "peak_x",   "2x",   "5x",   "D (baseline)")
pnl_sim(lag1,  "f_peak_x", "f_2x", "f_5x", "Follower +1 block")
pnl_sim(lag2,  "f_peak_x", "f_2x", "f_5x", "Follower +2 blocks")

# Multi-KOL only P&L
multi_base = [t for t in base if t["multi_kol"]]
multi_lag1 = [r for r in lag1 if r["multi_kol"]]
multi_lag2 = [r for r in lag2 if r["multi_kol"]]
print("  --- Multi-KOL trades only ---")
pnl_sim(multi_base, "peak_x",   "2x",   "5x",   "D (multi-KOL)")
pnl_sim(multi_lag1, "f_peak_x", "f_2x", "f_5x", "Follower +1 block (multi-KOL)")
pnl_sim(multi_lag2, "f_peak_x", "f_2x", "f_5x", "Follower +2 blocks (multi-KOL)")

# ── Sensitivity table (% premium) ────────────────────────────────────────────
print("=" * 70)
print("SENSITIVITY TABLE — Entry premium vs outcomes")
print("(How much does % price premium above D's entry cost you?)")
print("=" * 70)
print()
print(f"  {'Premium':>8} {'2x%':>7} {'5x%':>7} {'10x%':>7} {'Med Peak':>10} {'Avg Peak':>10}")
print("  " + "-" * 55)
for prem in [0, 5, 10, 15, 20, 30, 50, 75, 100]:
    sim = []
    for t in trades:
        f_entry = t["entry_mcap"] * (1 + prem/100)
        f_peak  = t["peak_mcap"] / f_entry
        sim.append({**t, "fpx": f_peak, "f2": f_peak >= 2, "f5": f_peak >= 5, "f10": f_peak >= 10})
    n  = len(sim)
    h2 = sum(1 for s in sim if s["f2"])
    h5 = sum(1 for s in sim if s["f5"])
    h10= sum(1 for s in sim if s["f10"])
    px = [s["fpx"] for s in sim]
    lbl = "← D" if prem == 0 else ""
    print(f"  {prem:>7}% {pct(h2/n):>7} {pct(h5/n):>7} {pct(h10/n):>7} {xf(sorted(px)[n//2]):>10} {xf(sum(px)/n):>10}  {lbl}")
print()

print("NOTE: Block lag model assumes constant price velocity from creation → D's entry.")
print("Actual premium depends on token velocity. Fast movers = larger premium per block.")
