#!/usr/bin/env python3
"""
Search the exit space for the best COMPOUNDING RATE, not the best per-trade edge.

    python turnover_search.py

A +1.49% edge per 7-day round is +0.211% a day. The same edge captured in two
days would be +0.74% a day — three and a half times the compounding rate from
exactly the same skill. Since these moves complete in hours (median 252 minutes
from +10% to +30%), a 7-day hold is mostly dead time holding a decaying asset.

So this sweeps take-profit against holding period and stop-loss, and ranks by
return PER DAY OF CAPITAL COMMITTED rather than per trade. A trade that makes 3%
in two days beats one that makes 5% in ten.

Every cell is the same 105 forward picks, so nothing here is a new selection
claim — only a different way of exiting the same names. Costs are charged both
ways, and a stop and target touched in the same minute resolve as the stop.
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
S = pd.read_parquet(OUT_DIR / "forward_retrain_scored.parquet")
picks = S.sort_values("_p", ascending=False).groupby("dayi").head(3).copy()

paths = []
cache = {}
for sym, g in picks.groupby("symbol"):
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
    O = d["open"].to_numpy(); HI = d["high"].to_numpy()
    LO = d["low"].to_numpy(); CL = d["close"].to_numpy()
    for e in g["entry_i"].to_numpy():
        e = int(e)
        if e + 7 * 1440 >= len(d):
            continue
        en = O[e]
        if np.isfinite(en) and en > 0:
            paths.append((en, HI[e:e + 7*1440], LO[e:e + 7*1440],
                          CL[e:e + 7*1440]))
print(f"{len(paths)} forward picks with full 7-day paths\n")


def outcome(en, hi, lo, cl, tp, sl, days):
    H = days * 1440
    h, l, c = hi[:H], lo[:H], cl[:H]
    iu = np.argmax(h >= en*(1+tp)) if (h >= en*(1+tp)).any() else 10**9
    il = (np.argmax(l <= en*(1-sl)) if sl and (l <= en*(1-sl)).any() else 10**9)
    if il <= iu and il < 10**9:
        return -sl, (il + 1) / 1440
    if iu < 10**9:
        return tp, (iu + 1) / 1440
    return c[-1]/en - 1.0, days


print(f"{'TP':<7}{'SL':<7}{'hold':<7}{'mean%':>8}{'win%':>7}"
      f"{'avg days':>10}{'%/day':>9}{'x in 60d':>10}")
rows = []
for tp in (0.10, 0.15, 0.20, 0.30, 0.50):
    for sl in (0.0, 0.10, 0.15, 0.25):
        for days in (1, 2, 3, 5, 7):
            rs, ds = [], []
            for en, hi, lo, cl in paths:
                r, dd = outcome(en, hi, lo, cl, tp, sl, days)
                rs.append(r - COST)
                ds.append(max(dd, 1/1440))
            rs = np.array(rs); ds = np.array(ds)
            m, avd = rs.mean(), ds.mean()
            per_day = (1 + m) ** (1/avd) - 1 if m > -1 else -1
            mult60 = (1 + per_day) ** 60 if per_day > -1 else 0
            rows.append({"tp": tp, "sl": sl, "days": days, "mean": m*100,
                         "win": 100*(rs > 0).mean(), "avg_days": avd,
                         "per_day": per_day*100, "mult60": mult60})
R = pd.DataFrame(rows)
R.to_csv(OUT_DIR / "turnover_search.csv", index=False)
top = R.sort_values("per_day", ascending=False).head(14)
for _, r in top.iterrows():
    print(f"+{r['tp']:<6.0%}{('-'+format(r['sl'],'.0%')) if r['sl'] else 'none':<7}"
          f"{int(r['days']):<7}{r['mean']:>7.2f}%{r['win']:>6.0f}%"
          f"{r['avg_days']:>10.2f}{r['per_day']:>8.3f}%{r['mult60']:>10.2f}x")

b = R.sort_values("per_day", ascending=False).iloc[0]
print(f"\nbest compounding: TP +{b['tp']:.0%} / "
      f"SL {'-'+format(b['sl'],'.0%') if b['sl'] else 'none'} / "
      f"max hold {int(b['days'])}d")
print(f"  {b['mean']:+.2f}% per trade, {b['win']:.0f}% win rate, "
      f"held {b['avg_days']:.2f} days on average")
print(f"  = {b['per_day']:+.3f}% per day of capital -> "
      f"{b['mult60']:.2f}x in 60 days if fully and continuously deployed")
print(f"\n  for $100 -> $1,000 in 60 days you need +3.91%/day "
      f"({10/max(b['mult60'],1e-9):.1f}x more than this)")
