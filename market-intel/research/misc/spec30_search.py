#!/usr/bin/env python3
"""
Target fixed at +30%. Search only what was arbitrarily chosen: gate and horizon.

    python spec30_search.py

The target is not a free parameter — it is the specification: +30% or more. A
previous sweep let the optimiser choose +20% because that cell scored best,
which is not an answer to the question asked.

Two settings WERE arbitrary and were never searched:

    GATE      capped at p>=0.30 because the sample thinned. Higher gates trade
              frequency for precision and the trade may be worth making.
    HORIZON   12 hours, chosen to match the 4-hourly decision cadence and for no
              other reason. A +30% move that arrives in 30 hours is still a
              +30% move; the only cost of waiting is capital tied up, which the
              compounding calculation already charges through concurrency.

So: TP fixed at +30%, stop and gate and horizon swept, race resolved minute by
minute. Concurrency is derived from the horizon rather than assumed — a 48-hour
hold at six decisions a day means twelve positions overlap, and each therefore
risks a twelfth of capital.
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

TP, COST = 0.30, 0.0059
HORIZONS = [12, 24, 48, 72]
MAXH = max(HORIZONS) * 60
S = pd.read_parquet(OUT_DIR / "intraday_scored.parquet")
cand = S[S["_p"] >= 0.20].copy()
nslot = S["slot"].nunique()
print(f"resolving {len(cand):,} candidates (p>=0.20) over up to "
      f"{max(HORIZONS)}h…", flush=True)

cache, paths = {}, []
for sym, g in cand.groupby("symbol"):
    try:
        d = klines.load("um", sym)[["open", "high", "low", "close"]]
    except Exception:                                          # noqa: BLE001
        continue
    O = d["open"].to_numpy(); HI = d["high"].to_numpy()
    LO = d["low"].to_numpy(); CL = d["close"].to_numpy()
    n = len(d)
    for i, p in zip(g["i"].to_numpy(), g["_p"].to_numpy()):
        e = int(i) + 1
        if e + MAXH >= n:
            continue
        en = O[e]
        if not np.isfinite(en) or en <= 0:
            continue
        paths.append((float(p), float(en),
                      HI[e:e+MAXH].copy().astype("float32"),
                      LO[e:e+MAXH].copy().astype("float32"),
                      CL[e:e+MAXH].copy().astype("float32")))
    del d, O, HI, LO, CL
print(f"{len(paths):,} paths\n", flush=True)

print(f"TP fixed at +{TP:.0%}")
print(f"{'gate':<7}{'horiz':<8}{'SL':<7}{'n':>6}{'/30d':>7}{'conc':>6}"
      f"{'hit+30%':>9}{'win%':>7}{'EV/trade':>10}{'x per 30d':>12}")
rows = []
for thr in (0.20, 0.25, 0.30, 0.35, 0.40):
    sub = [p for p in paths if p[0] >= thr]
    if len(sub) < 50:
        continue
    n30 = len(sub)/nslot*6*30
    for hh in HORIZONS:
        H = hh*60
        conc = max(hh/4.0, 1.0)          # 6 slots/day, horizon hh hours
        for sl in (0.20, 0.35, 0.50, 0.0):
            rs, hits = [], 0
            for _p, en, hi, lo, cl in sub:
                h, l = hi[:H], lo[:H]
                up = (h >= en*(1+TP))
                iu = int(np.argmax(up)) if up.any() else 10**9
                hits += 1 if up.any() else 0
                il = (int(np.argmax(l <= en*(1-sl)))
                      if sl and (l <= en*(1-sl)).any() else 10**9)
                if il <= iu and il < 10**9:
                    rs.append(-sl)
                elif iu < 10**9:
                    rs.append(TP)
                else:
                    rs.append(cl[H-1]/en - 1.0)
            r = np.array(rs) - COST
            ev = r.mean()
            per = ev/conc
            mult = (1+per)**n30 if per > -1 else 0
            rows.append({"gate": thr, "h": hh, "sl": sl, "n": len(r),
                         "n30": n30, "conc": conc, "hit": 100*hits/len(r),
                         "win": 100*(r > 0).mean(), "ev": ev*100,
                         "mult": mult})
            if mult > 1.05:
                slab = f"-{sl:.0%}" if sl else "none"
                print(f"{thr:<7.2f}{hh:<8}{slab:<7}{len(r):>6}{n30:>7.0f}"
                      f"{conc:>6.0f}{100*hits/len(r):>8.1f}%"
                      f"{100*(r > 0).mean():>6.0f}%{ev*100:>9.2f}%"
                      f"{mult:>12.2f}x")
R = pd.DataFrame(rows)
R.to_csv(OUT_DIR / "spec30_search.csv", index=False)
print(f"\n{(R['mult'] > 1).sum()} of {len(R)} configurations are profitable")
b = R.sort_values("mult", ascending=False).iloc[0]
slab = f"-{b['sl']:.0%}" if b['sl'] else "no stop"
print(f"\nBEST at TP +{TP:.0%}: gate p>={b['gate']:.2f}, horizon "
      f"{int(b['h'])}h, stop {slab}")
print(f"  reaches +30%: {b['hit']:.1f}% of trades | win {b['win']:.0f}% | "
      f"EV {b['ev']:+.2f}%/trade")
print(f"  {b['n30']:.0f} trades/30d, {b['conc']:.0f} concurrent -> "
      f"**{b['mult']:.2f}x per 30 days**")
print(f"  $100 -> ${100*b['mult']:,.0f} in a month at 1x")
print("\ntop 10:")
print(R.nlargest(10, "mult")[["gate", "h", "sl", "n30", "hit", "win", "ev",
                              "mult"]].to_string(index=False,
                                                 float_format=lambda v: f"{v:,.2f}"))
