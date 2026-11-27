#!/usr/bin/env python3
"""
The selection works; the entry does not. How much of the loss is entry timing?

    python entry_timing.py

The p>=0.60 signals reach +50% about 77% of the time, yet 59% of them liquidate
first at 10x. The coin was identified correctly and the trade still lost, which
makes entry the binding constraint rather than prediction.

Two things about the current entry are worth suspecting immediately:

  * it fires at the first bar after MIDNIGHT UTC, which is an artefact of using
    a daily decision loop and corresponds to nothing in the market. For four.meme
    and BSC-adjacent names the active session is Asian hours, so midnight UTC is
    roughly the start of it, not a considered choice.
  * it is unconditional. It buys whatever the price is at that instant, so a
    signal that arrives mid-spike buys the top of the spike.

So this measures how far these trades go AGAINST the entry before they work
(MAE), then tests entries that a person would actually consider:

    IMMEDIATE   what we do now, the baseline
    PULLBACK    a resting limit order X% below, filled only if price comes to it
    BREAKOUT    wait for a move above the entry-day high, buy the confirmation
    HOUR        the same unconditional entry, at each hour of the day
    SCALE       split the stake across several hours

A pullback entry both improves the price AND moves the liquidation barrier
further away, so it should help twice — but it also misses the trades that never
look back, which are exactly the best ones. That trade-off is the whole question,
and unfilled orders are counted as no-trades rather than quietly dropped.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from profit_eval import kl                                    # noqa: E402
from vss.config import OUT_DIR                                # noqa: E402

FEE_BPS, SLIP_BPS, DAYS = 4.5, 25.0, 7
S = pd.read_csv(OUT_DIR / "leverage_sim.csv").sort_values("entry_ts")
S = S.reset_index(drop=True)
H = DAYS * 1440
print(f"{len(S)} signals at p>=0.60 | {S['symbol'].nunique()} coins\n")


def paths():
    """(entry_index, price arrays) per signal — read once, reused by every test."""
    out = []
    for sym, grp in S.groupby("symbol"):
        d = kl(sym)
        O = d["open"].to_numpy(); HI = d["high"].to_numpy()
        LO = d["low"].to_numpy(); CL = d["close"].to_numpy(); TS = d["ts"].to_numpy()
        for k, e in zip(grp.index, grp["entry_i"].to_numpy()):
            e = int(e)
            out.append((k, O[e], HI[e:e + H], LO[e:e + H], CL[e:e + H], TS[e]))
    return sorted(out, key=lambda r: r[0])


P = paths()

print("HOW FAR DO THESE GO AGAINST US FIRST?")
mae, mae_win = [], []
for k, en, hi, lo, cl, ts in P:
    reached = (hi >= en * 1.50).any()
    i = int(np.argmax(hi >= en * 1.50)) if reached else len(hi)
    m = lo[:max(i, 1)].min() / en - 1.0        # worst dip BEFORE the target
    mae.append(m)
    if reached:
        mae_win.append(m)
mae = np.array(mae); mae_win = np.array(mae_win)
print(f"  all signals   median MAE {np.median(mae)*100:6.1f}%   "
      f"25th {np.percentile(mae,25)*100:6.1f}%")
print(f"  WINNERS only  median MAE {np.median(mae_win)*100:6.1f}%   "
      f"25th {np.percentile(mae_win,25)*100:6.1f}%   n={len(mae_win)}")
for thr in (0.05, 0.09, 0.15, 0.19, 0.32):
    print(f"  winners that dip more than -{thr:.0%} before paying: "
          f"{(mae_win <= -thr).mean()*100:5.1f}%")


def outcome(entry_px, hi, lo, cl, tp, liq, start=0):
    h, l = hi[start:], lo[start:]
    if len(h) == 0:
        return None
    iu = np.argmax(h >= entry_px * (1 + tp)) if (h >= entry_px * (1 + tp)).any() else 10**9
    il = np.argmax(l <= entry_px * (1 - liq)) if (l <= entry_px * (1 - liq)).any() else 10**9
    if il <= iu and il < 10**9:
        return -liq, "LIQ"
    if iu < 10**9:
        return tp, "TP"
    return cl[start:][-1] / entry_px - 1.0, "TIME"


def report(label, results, lev, n_signals):
    cost = 2 * (FEE_BPS + SLIP_BPS) / 10_000.0
    filled = [r for r in results if r is not None]
    if not filled:
        print(f"  {label:<24} no fills")
        return None
    rets = np.clip(np.array([r[0] for r in filled]) * lev - cost * lev, -1.0, None)
    kinds = pd.Series([r[1] for r in filled]).value_counts(normalize=True) * 100
    # unfilled = no trade, so per-SIGNAL expectancy scales by the fill rate
    fill = len(filled) / n_signals
    bal = 100.0
    for r in rets:
        bal += bal * 0.10 * r
    print(f"  {label:<24}{fill*100:>6.0f}%{kinds.get('TP',0):>8.1f}%"
          f"{kinds.get('LIQ',0):>8.1f}%{rets.mean()*100:>10.1f}%"
          f"{rets.mean()*fill*100:>11.1f}%{bal:>9,.0f}")
    return rets.mean() * fill


for lev in (10, 5):
    liq = 1.0 / lev - 0.01
    print(f"\n=== {lev}x  (liquidation at {-liq:.0%}), target +50%, "
          f"10% of account per signal ===")
    print(f"  {'entry':<24}{'fill':>6}{'TP%':>8}{'LIQ%':>8}{'EV/fill':>10}"
          f"{'EV/signal':>11}{'$100->':>9}")

    report("IMMEDIATE (now)", [outcome(en, hi, lo, cl, 0.50, liq)
                               for _, en, hi, lo, cl, _ in P], lev, len(P))

    for pb in (0.02, 0.04, 0.06, 0.10):
        res = []
        for _, en, hi, lo, cl, _ in P:
            tgt = en * (1 - pb)
            if not (lo <= tgt).any():
                res.append(None)
                continue
            j = int(np.argmax(lo <= tgt))
            res.append(outcome(tgt, hi, lo, cl, 0.50, liq, start=j))
        report(f"PULLBACK -{pb:.0%} limit", res, lev, len(P))

    for bo in (0.02, 0.05):
        res = []
        for _, en, hi, lo, cl, _ in P:
            tgt = en * (1 + bo)
            if not (hi >= tgt).any():
                res.append(None)
                continue
            j = int(np.argmax(hi >= tgt))
            res.append(outcome(tgt, hi, lo, cl, 0.50, liq, start=j))
        report(f"BREAKOUT +{bo:.0%}", res, lev, len(P))

    for hrs in (6, 12, 24):
        res = []
        for _, en, hi, lo, cl, _ in P:
            if len(cl) <= hrs * 60:
                res.append(None)
                continue
            px = float(cl[:hrs * 60].mean())      # average over the window
            res.append(outcome(px, hi, lo, cl, 0.50, liq, start=hrs * 60))
        report(f"SCALE IN over {hrs}h", res, lev, len(P))
print("\n(EV/signal already accounts for unfilled orders as no-trades)")
