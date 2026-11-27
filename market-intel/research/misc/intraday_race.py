#!/usr/bin/env python3
"""
Resolve the real minute-by-minute race on the intraday signals.

    python intraday_race.py

The bounded estimate said negative EV, but it charged every ambiguous day 65% to
the stop and only tested stops down to -15%. Two things now say that was wrong:
among candidates that move 30% in either direction, 70.1% move UP; and at daily
resolution a -10% stop destroyed two-thirds of the eventual winners because
these coins dip before they run.

So this stops estimating and resolves the actual sequence, minute by minute,
from the exact decision index — for a grid of targets and stops including much
wider ones. A stop and target touched in the same minute resolve as the STOP.

Then it compounds: six decision slots a day, a 12-hour horizon, so at most three
positions overlap and each trade risks a third of capital.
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

COST, H = 0.0059, 12*60
S = pd.read_parquet(OUT_DIR / "intraday_scored.parquet")
cand = S[S["_p"] >= 0.15].copy()
print(f"resolving {len(cand):,} candidates (p>=0.15) minute by minute…",
      flush=True)

cache, paths = {}, []
for sym, g in cand.groupby("symbol"):
    if sym not in cache:
        try:
            cache[sym] = klines.load("um", sym)[["open", "high", "low", "close"]]
            if len(cache) > 6:
                cache.pop(next(iter(cache)))
        except Exception:                                      # noqa: BLE001
            continue
    d = cache.get(sym)
    if d is None:
        continue
    O = d["open"].to_numpy(); HI = d["high"].to_numpy()
    LO = d["low"].to_numpy(); CL = d["close"].to_numpy()
    n = len(d)
    for i, p, slot in zip(g["i"].to_numpy(), g["_p"].to_numpy(),
                          g["slot"].to_numpy()):
        e = int(i) + 1
        if e + H >= n:
            continue
        en = O[e]
        if not np.isfinite(en) or en <= 0:
            continue
        # .copy() is load-bearing: a numpy slice is a VIEW, so storing slices
        # keeps every symbol's full 1-minute history alive and the process is
        # OOM-killed partway through.
        paths.append((float(p), int(slot), en,
                      HI[e:e+H].copy().astype("float32"),
                      LO[e:e+H].copy().astype("float32"),
                      float(CL[e+H-1])))
print(f"{len(paths):,} paths resolved\n", flush=True)

nslot = S["slot"].nunique()
print(f"{'gate':<7}{'TP':<6}{'SL':<7}{'n':>7}{'/30d':>7}{'win%':>7}"
      f"{'stop%':>7}{'EV/trade':>10}{'x per 30d':>12}")
rows = []
for thr in (0.15, 0.20, 0.25, 0.30):
    sub = [p for p in paths if p[0] >= thr]
    if len(sub) < 60:
        continue
    n30 = len(sub)/nslot*6*30
    for tp in (0.20, 0.30, 0.50):
        for sl in (0.15, 0.25, 0.35, 0.50):
            rs = []
            for _p, _s, en, hi, lo, cl_last in sub:
                iu = (np.argmax(hi >= en*(1+tp))
                      if (hi >= en*(1+tp)).any() else 10**9)
                il = (np.argmax(lo <= en*(1-sl))
                      if (lo <= en*(1-sl)).any() else 10**9)
                if il <= iu and il < 10**9:
                    rs.append(-sl)
                elif iu < 10**9:
                    rs.append(tp)
                else:
                    rs.append(cl_last/en - 1.0)
            r = np.array(rs) - COST
            ev = r.mean()
            per = ev/3.0                      # 3 concurrent slots
            mult = (1+per)**n30 if per > -1 else 0
            rows.append({"gate": thr, "tp": tp, "sl": sl, "n": len(r),
                         "n30": n30, "win": 100*(r > 0).mean(),
                         "ev": ev*100, "mult": mult})
            if mult > 1.5 or (tp == 0.30 and sl == 0.35):
                print(f"{thr:<7.2f}+{tp:<5.0%}-{sl:<6.0%}{len(r):>7}{n30:>7.0f}"
                      f"{100*(r > 0).mean():>6.0f}%"
                      f"{100*(r <= -sl+1e-9).mean():>6.0f}%"
                      f"{ev*100:>9.2f}%{mult:>12.2f}x")
R = pd.DataFrame(rows)
R.to_csv(OUT_DIR / "intraday_race.csv", index=False)
b = R.sort_values("mult", ascending=False).iloc[0]
print(f"\nBEST: gate p>={b['gate']:.2f}, TP +{b['tp']:.0%}, SL -{b['sl']:.0%}")
print(f"  EV {b['ev']:+.2f}%/trade, win {b['win']:.0f}%, "
      f"{b['n30']:.0f} trades/30d, 1/3 capital each")
print(f"  -> {b['mult']:.2f}x per 30 days at 1x leverage")
print(f"  $100 -> ${100*b['mult']:,.0f} in a month")
print(f"\ntop 8 configurations by monthly multiple:")
print(R.nlargest(8, "mult")[["gate", "tp", "sl", "n30", "win", "ev", "mult"]]
      .to_string(index=False, float_format=lambda v: f"{v:,.2f}"))
