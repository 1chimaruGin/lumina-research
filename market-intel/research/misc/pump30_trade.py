#!/usr/bin/env python3
"""
Does the +30% actually get captured? Intraday race, then the money path.

    python pump30_trade.py

The model predicts that a day reaches +30% above its open. A trade needs more
than that: entering at the open with a +30% target and a -10% stop, the target
must be touched BEFORE the stop. A day can do both — dip 10% at 3am and run 40%
by noon — and that trade is a loss, not a win.

So this resolves the race minute by minute, then prices the result. Stop and
target touched in the same minute resolve as the STOP, because the bar does not
say which came first and assuming the good one is how a backtest lies.

Leverage is modelled with its liquidation price. Below about 9x the -10% stop
fires first and caps the loss; above it the exchange closes the position before
the stop can, which is a different and much worse risk profile.

The goal being priced: $100 -> $1,000 in 30 days, which is +8.0% a day.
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

TP, SL = 0.30, 0.10
COST = 2 * (4.5 + 25.0) / 10_000.0
S = pd.read_parquet(OUT_DIR / "pump30_scored.parquet")
print(f"{len(S):,} scored coin-days | base {S['Y'].mean()*100:.2f}%\n")

# resolve the intraday race for every candidate above a usable threshold
cand = S[S["_p"] >= 0.15].copy()
print(f"resolving {len(cand):,} candidates (p>=0.15) minute by minute…",
      flush=True)
cache = {}
res, lowmark = [], []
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
        i0 = int(np.searchsorted(TS, s0)); i1 = int(np.searchsorted(TS, s0 + 86_400_000))
        if i1 - i0 < 1200:
            continue
        en = O[i0]
        if not np.isfinite(en) or en <= 0:
            continue
        hi = HI[i0:i1]; lo = LO[i0:i1]
        iu = np.argmax(hi >= en*(1+TP)) if (hi >= en*(1+TP)).any() else 10**9
        il = np.argmax(lo <= en*(1-SL)) if (lo <= en*(1-SL)).any() else 10**9
        res.append({"ix": ix, "_p": g.at[ix, "_p"], "Y": g.at[ix, "Y"],
                    "day": day,
                    "won": 1 if iu < il else 0,
                    "stopped": 1 if (il <= iu and il < 10**9) else 0,
                    "flat_ret": CL[i1-1]/en - 1.0,
                    "min_frac": lo.min()/en - 1.0})
R = pd.DataFrame(res)
print(f"{len(R):,} resolved\n")

print("=" * 64)
print("CAPTURE: does the +30% arrive before the -10%?")
print("=" * 64)
print(f"  {'gate':<7}{'n':>7}{'days':>6}{'reached +30%':>14}{'CAPTURED':>10}"
      f"{'stopped':>9}{'neither':>9}{'EV/trade':>10}")
rows = []
for thr in (0.15, 0.20, 0.25, 0.30, 0.35, 0.40):
    K = R[R["_p"] >= thr]
    if len(K) < 20:
        continue
    won = K["won"].mean(); stop = K["stopped"].mean()
    neither = 1 - won - stop
    flat = K[(K.won == 0) & (K.stopped == 0)]["flat_ret"].mean()
    ev = won*TP - stop*SL + neither*(flat if np.isfinite(flat) else 0) - COST
    print(f"  {thr:<7.2f}{len(K):>7}{K['day'].nunique():>6}"
          f"{K['Y'].mean()*100:>13.1f}%{won*100:>9.1f}%{stop*100:>8.1f}%"
          f"{neither*100:>8.1f}%{ev*100:>9.2f}%")
    rows.append({"gate": thr, "n": len(K), "days": int(K["day"].nunique()),
                 "won": won*100, "ev": ev*100})
T = pd.DataFrame(rows)
T.to_csv(OUT_DIR / "pump30_capture.csv", index=False)

ND = S["day"].nunique()
print(f"\n{'='*64}\n$100 -> $1,000 in 30 days (needs +8.0%/day)\n{'='*64}")
rng = np.random.default_rng(3)
print(f"  {'gate':<7}{'lev':<5}{'trades/30d':>12}{'median $':>11}{'p90 $':>9}"
      f"{'P(>=1k)':>9}{'P(ruin)':>9}{'P(>=3x)':>9}")
out = []
for thr in (0.20, 0.25, 0.30, 0.35, 0.40):
    K = R[R["_p"] >= thr]
    if len(K) < 25:
        continue
    per_day = len(K) / ND
    for lev in (1, 2, 3, 5):
        liq = 1.0/lev - 0.01 if lev > 1 else 9.9
        eff = min(SL, liq)
        g = K.copy()
        # re-resolve the loss side at this leverage's effective stop
        g["r"] = np.where(g["won"] == 1, TP,
                          np.where(g["min_frac"] <= -eff, -eff, g["flat_ret"]))
        r = g["r"].to_numpy()
        fin = np.empty(4000)
        ntr = max(int(round(per_day * 30)), 1)
        for k in range(4000):
            bal = 100.0
            for _ in range(ntr):
                j = rng.integers(0, len(r))
                bal += max(bal * lev * (r[j] - COST), -bal)
                if bal <= 1.0:
                    bal = 0.0
                    break
            fin[k] = bal
        out.append({"gate": thr, "lev": lev, "trades": ntr,
                    "med": np.median(fin), "p90": np.percentile(fin, 90),
                    "hit": 100*(fin >= 1000).mean(),
                    "ruin": 100*(fin <= 1).mean(),
                    "x3": 100*(fin >= 300).mean()})
        x = out[-1]
        print(f"  {thr:<7.2f}{lev}x{'':<3}{ntr:>12}{x['med']:>11,.0f}"
              f"{x['p90']:>9,.0f}{x['hit']:>8.1f}%{x['ruin']:>8.1f}%"
              f"{x['x3']:>8.1f}%")
O = pd.DataFrame(out)
O.to_csv(OUT_DIR / "pump30_path.csv", index=False)
b = O.sort_values("hit", ascending=False).iloc[0]
print(f"\n  best P(reach $1,000 in 30d): {b['hit']:.1f}% at p>={b['gate']:.2f} "
      f"/ {b['lev']:.0f}x  (median ${b['med']:,.0f}, ruin {b['ruin']:.0f}%)")
safe = O[O["ruin"] <= 5].sort_values("hit", ascending=False)
if len(safe):
    s = safe.iloc[0]
    print(f"  best with ruin <=5%: p>={s['gate']:.2f} / {s['lev']:.0f}x -> "
          f"P(1k) {s['hit']:.1f}%, median ${s['med']:,.0f}, "
          f"P(3x) {s['x3']:.0f}%")
