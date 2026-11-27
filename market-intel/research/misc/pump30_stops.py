#!/usr/bin/env python3
"""
The stop is throwing away the winners. Find the one that doesn't.

    python pump30_stops.py

At p>=0.40 the model names days that reach +30% 56.9% of the time — a 40x lift
on a 1.4% base. Only 25.5% of those trades capture it, because 66.7% touch -10%
first. These coins dip before they run, and a 10% stop is inside the noise.

So the stop is swept from tight to none, along with the target and the entry.
Three entries are compared, because when you buy decides how much of the dip you
eat:

    OPEN          buy the day's open, the decision point
    CONFIRM +3%   wait for the move to start; misses trades that never confirm
    DIP -5%       a resting bid below the open; misses trades that never dip

Reported per trade AND as expectancy per day of capital, since a wider stop that
wins more often can still lose to a tighter one that recycles faster.

No leverage here — leverage multiplies whatever this finds, and finding it is
the job. A stop wider than 1/leverage is not a stop at all, which constrains
what leverage is usable once the best stop is known.
"""

from __future__ import annotations

import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
warnings.filterwarnings("ignore")

from vss import klines                                        # noqa: E402
from vss.config import OUT_DIR                                # noqa: E402

COST = 2 * (4.5 + 25.0) / 10_000.0
S = pd.read_parquet(OUT_DIR / "pump30_scored.parquet")
cand = S[S["_p"] >= 0.20].copy()
print(f"{len(cand):,} candidates at p>=0.20, "
      f"{cand['day'].nunique()} days\n", flush=True)

# cache each candidate day's intraday path once
paths, cache = [], {}
for sym, g in cand.groupby("symbol"):
    if sym not in cache:
        if len(cache) >= 15:
            cache.pop(next(iter(cache)))
        try:
            cache[sym] = klines.load("um", sym)[["ts", "open", "high", "low", "close"]]
        except Exception:                                      # noqa: BLE001
            continue
    d = cache.get(sym)
    if d is None:
        continue
    TS = d["ts"].to_numpy(); O = d["open"].to_numpy()
    HI = d["high"].to_numpy(); LO = d["low"].to_numpy(); CL = d["close"].to_numpy()
    for ix, day in zip(g.index, g["day"].to_numpy()):
        s0 = int(day) * 86_400_000
        i0 = int(np.searchsorted(TS, s0)); i1 = int(np.searchsorted(TS, s0+86_400_000))
        if i1 - i0 < 1200:
            continue
        en = O[i0]
        if np.isfinite(en) and en > 0:
            paths.append((float(g.at[ix, "_p"]), en,
                          HI[i0:i1], LO[i0:i1], CL[i0:i1]))
print(f"{len(paths):,} intraday paths resolved\n", flush=True)


def run(sub, tp, sl, entry_mode, entry_lvl):
    rs = []
    for _p, en0, hi, lo, cl in sub:
        if entry_mode == "open":
            j, en = 0, en0
        elif entry_mode == "confirm":
            trig = en0 * (1 + entry_lvl)
            if not (hi >= trig).any():
                continue
            j, en = int(np.argmax(hi >= trig)), trig
        else:                                   # dip
            trig = en0 * (1 - entry_lvl)
            if not (lo <= trig).any():
                continue
            j, en = int(np.argmax(lo <= trig)), trig
        h, l, c = hi[j:], lo[j:], cl[j:]
        if len(h) < 5:
            continue
        iu = np.argmax(h >= en*(1+tp)) if (h >= en*(1+tp)).any() else 10**9
        il = np.argmax(l <= en*(1-sl)) if sl and (l <= en*(1-sl)).any() else 10**9
        if il <= iu and il < 10**9:
            rs.append(-sl - COST)
        elif iu < 10**9:
            rs.append(tp - COST)
        else:
            rs.append(c[-1]/en - 1.0 - COST)
    return np.array(rs)


ND = S["day"].nunique()
print("=" * 74)
print("STOP SWEEP — entry at the OPEN, target +30%")
print("=" * 74)
print(f"  {'gate':<7}{'stop':<8}{'n':>6}{'win%':>7}{'EV/trade':>10}"
      f"{'trades/30d':>12}{'x in 30d':>10}")
rows = []
for thr in (0.25, 0.30, 0.35, 0.40):
    sub = [p for p in paths if p[0] >= thr]
    if len(sub) < 30:
        continue
    for sl in (0.10, 0.15, 0.20, 0.30, 0.50, 0.0):
        r = run(sub, 0.30, sl, "open", 0)
        if len(r) < 25:
            continue
        n30 = len(r) / ND * 30
        mult = (1 + r.mean()) ** n30 if r.mean() > -1 else 0
        lab = f"-{sl:.0%}" if sl else "none"
        print(f"  {thr:<7.2f}{lab:<8}{len(r):>6}{100*(r>0).mean():>6.0f}%"
              f"{r.mean()*100:>9.2f}%{n30:>12.0f}{mult:>10.2f}x")
        rows.append({"gate": thr, "sl": sl, "entry": "open", "n": len(r),
                     "ev": r.mean()*100, "n30": n30, "mult": mult})

print("\n" + "=" * 74)
print("ENTRY SWEEP — best stop per gate, target +30%")
print("=" * 74)
print(f"  {'gate':<7}{'entry':<14}{'stop':<8}{'n':>6}{'fill%':>7}{'win%':>7}"
      f"{'EV/trade':>10}{'x in 30d':>10}")
for thr in (0.30, 0.35, 0.40):
    sub = [p for p in paths if p[0] >= thr]
    if len(sub) < 30:
        continue
    for mode, lvl, lab in (("open", 0, "open"), ("confirm", 0.03, "confirm +3%"),
                           ("confirm", 0.05, "confirm +5%"),
                           ("dip", 0.05, "dip -5%"), ("dip", 0.10, "dip -10%")):
        for sl in (0.20, 0.30):
            r = run(sub, 0.30, sl, mode, lvl)
            if len(r) < 20:
                continue
            n30 = len(r) / ND * 30
            mult = (1 + r.mean()) ** n30 if r.mean() > -1 else 0
            print(f"  {thr:<7.2f}{lab:<14}{'-'+format(sl,'.0%'):<8}{len(r):>6}"
                  f"{100*len(r)/len(sub):>6.0f}%{100*(r>0).mean():>6.0f}%"
                  f"{r.mean()*100:>9.2f}%{mult:>10.2f}x")
            rows.append({"gate": thr, "sl": sl, "entry": lab, "n": len(r),
                         "ev": r.mean()*100, "n30": n30, "mult": mult})

R = pd.DataFrame(rows)
R.to_csv(OUT_DIR / "pump30_stops.csv", index=False)
b = R.sort_values("mult", ascending=False).iloc[0]
print(f"\nBEST unleveraged: gate p>={b['gate']:.2f}, entry {b['entry']}, "
      f"stop -{b['sl']:.0%}")
print(f"  EV {b['ev']:+.2f}% per trade, {b['n30']:.0f} trades in 30 days "
      f"-> {b['mult']:.2f}x")
print(f"  $100 -> ${100*b['mult']:,.0f} in 30 days at 1x, fully deployed")
usable_lev = int(1 / max(b["sl"], 0.01)) if b["sl"] else 1
print(f"  stop -{b['sl']:.0%} allows at most ~{usable_lev}x before liquidation "
      f"pre-empts the stop")
print(f"\n-> {OUT_DIR / 'pump30_stops.csv'}")
