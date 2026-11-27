#!/usr/bin/env python3
"""
The p>=0.60 signals are positive expectancy and still went to zero. Fix sizing.

    python sizing_sweep.py

At 10x, full-stake compounding on these signals ends at $0 despite +78% expected
return per trade. That is not a contradiction: with a 59% chance of liquidation
per trade, a run of ten losses is ordinary, and ten full-stake losses is the end
of the account regardless of what the mean says. Expected value describes the
average of many parallel universes; an account lives in one sequence.

So this sweeps the two levers that actually decide the outcome:

    LEVERAGE   sets WHERE the liquidation barrier sits. At 10x it is -9%, which
               these coins cross casually; at 3x it is -32%, which is a real
               move. Lower leverage does not merely reduce risk here, it changes
               which trades survive at all.
    SIZE       what fraction of the account rides on each signal.

Both are reported as terminal balance on the ACTUAL chronological sequence, with
max drawdown and worst losing streak, because those are what decide whether a
strategy is survivable rather than merely profitable on paper.

Signals are reused from leverage_sim.csv, so no model is refitted and the
selection is identical across every cell.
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
S = pd.read_csv(OUT_DIR / "leverage_sim.csv")
S = S.sort_values("entry_ts").reset_index(drop=True)
print(f"{len(S)} signals | {S['symbol'].nunique()} coins\n")


def race(sel, tp, liq):
    H = DAYS * 1440
    out = np.full(len(sel), np.nan)
    res = np.empty(len(sel), dtype=object)
    for sym, grp in sel.groupby("symbol"):
        d = kl(sym)
        O = d["open"].to_numpy(); HI = d["high"].to_numpy()
        LO = d["low"].to_numpy(); CL = d["close"].to_numpy()
        for k, e in zip(grp.index, grp["entry_i"].to_numpy()):
            e = int(e); en = O[e]
            hi = HI[e:e + H]; lo = LO[e:e + H]
            iu = np.argmax(hi >= en * (1 + tp)) if (hi >= en * (1 + tp)).any() else 10**9
            il = np.argmax(lo <= en * (1 - liq)) if (lo <= en * (1 - liq)).any() else 10**9
            if il <= iu and il < 10**9:
                out[k], res[k] = -liq, "LIQ"
            elif iu < 10**9:
                out[k], res[k] = tp, "TP"
            else:
                out[k], res[k] = CL[e + H - 1] / en - 1.0, "TIME"
    return out, res


def run(px_ret, lev, frac):
    cost = 2 * (FEE_BPS + SLIP_BPS) / 10_000.0
    acct = np.clip(px_ret * lev - cost * lev, -1.0, None)
    bal, peak, mdd, run_, mx = 100.0, 100.0, 0.0, 0, 0
    for r in acct:
        bal += bal * frac * r
        if bal <= 1e-6:
            bal = 0.0
            break
        peak = max(peak, bal)
        mdd = max(mdd, 1 - bal / peak)
        run_ = run_ + 1 if r < 0 else 0
        mx = max(mx, run_)
    return bal, mdd, mx, acct.mean()


print("LIQUIDATION RATE BY LEVERAGE (target +50%)")
print(f"{'lev':<6}{'liq at':>9}{'TP%':>8}{'LIQ%':>8}{'TIME%':>8}{'EV/trade':>11}")
paths = {}
for lev in (1, 2, 3, 5, 10):
    liq = 1.0 / lev - 0.01 if lev > 1 else 0.99
    pr, rs = race(S, 0.50, liq)
    paths[lev] = (pr, liq)
    v = pd.Series(rs).value_counts(normalize=True) * 100
    cost = 2 * (FEE_BPS + SLIP_BPS) / 10_000.0
    ev = np.clip(pr * lev - cost * lev, -1.0, None).mean()
    print(f"{lev}x{'':<4}{-liq:>8.0%}{v.get('TP',0):>7.1f}%{v.get('LIQ',0):>7.1f}%"
          f"{v.get('TIME',0):>7.1f}%{ev*100:>10.1f}%")

print("\nTERMINAL BALANCE FROM $100 (actual sequence, compounded)")
print(f"{'lev':<6}" + "".join(f"{f'{int(f*100)}%':>12}" for f in
                              (0.02, 0.05, 0.10, 0.25, 0.50, 1.00)))
best = None
for lev in (1, 2, 3, 5, 10):
    pr, liq = paths[lev]
    cells = []
    for frac in (0.02, 0.05, 0.10, 0.25, 0.50, 1.00):
        bal, mdd, mx, ev = run(pr, lev, frac)
        cells.append(f"{bal:>11,.0f}")
        if best is None or bal > best[0]:
            best = (bal, lev, frac, mdd, mx)
    print(f"{lev}x{'':<4}" + "".join(cells))

bal, lev, frac, mdd, mx = best
print(f"\nbest cell: {lev}x staking {frac:.0%} per signal  ->  ${bal:,.0f} "
      f"from $100")
print(f"  max drawdown {mdd:.0%}   longest losing streak {mx}")
print(f"  over {len(S)} signals spanning "
      f"{(pd.to_datetime(S['dday']).max()-pd.to_datetime(S['dday']).min()).days} days")

print("\nSAME, but risking only what a liquidation costs (fixed-fraction, 10x)")
pr, liq = paths[10]
for frac in (0.02, 0.05, 0.10, 0.20):
    bal, mdd, mx, ev = run(pr, 10, frac)
    print(f"  10x, {frac:>4.0%} per signal -> ${bal:>10,.0f}   "
          f"maxDD {mdd:>4.0%}   worst streak {mx}")
print("\n(EV per trade is identical in every cell; only survival differs)")
