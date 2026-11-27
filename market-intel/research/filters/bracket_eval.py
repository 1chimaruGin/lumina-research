#!/usr/bin/env python3
"""
Score the bands on the rule that is actually traded: +10% target, -5% stop.

    python research/filters/bracket_eval.py

Every hit rate reported in this project so far used `max_gain >= 0.10` -- did
the price touch +10% at ANY point in 24 hours. That is not a tradeable
outcome. A spike that falls 13% and then recovers to +11% counts as a win by
that measure and as a stop-out in a real account.

The rule here, stated by the user:

    WIN     the high touches +10% BEFORE the low touches -5%
    LOSE    the low touches -5% first
    LOSE    neither happens inside the 24h window

Two deliberate choices, both conservative:

  * A stop-out is FINAL. Once -5% trades, the position is closed and whatever
    the price does afterwards is irrelevant. This is why an open window can
    already be a decided loss -- JCTUSDT stopped 168 minutes in while its
    24h window still had 13 hours to run.

  * When both levels trade inside the SAME minute, the stop is assumed to have
    hit first. One-minute bars cannot order two touches within the bar, and
    guessing in our own favour is how backtests start lying.
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import warnings
import numpy as np
import pandas as pd

from improve_models import wilson
from live.common import AFTER, MIN
from vss import klines
from vss.config import OUT_DIR

warnings.filterwarnings("ignore")
TARGET, STOP = 0.10, -0.05


def race(sym: str, g: pd.DataFrame) -> list[dict]:
    try:
        d = klines.load("um", sym)
    except Exception:                                           # noqa: BLE001
        return []
    if d is None or d.empty:
        return []
    t = d.ts.to_numpy()
    H = d.high.to_numpy(float); L = d.low.to_numpy(float)
    out = []
    for ts in g.ts.to_numpy():
        i = int(np.searchsorted(t, ts))
        if i >= len(t) or t[i] != ts:
            continue
        e = i + 1
        if e >= len(t) or t[e] != ts + MIN:
            continue
        en = (H[e] + L[e])/2
        if not np.isfinite(en) or en <= 0:
            continue
        m0 = e + 1
        j = min(m0 + AFTER, len(t), int(np.searchsorted(t, ts + 2*MIN + AFTER*MIN)))
        if j - m0 < AFTER - 40:          # need an essentially complete window
            continue
        hi, lo = H[m0:j], L[m0:j]
        up = np.flatnonzero(hi/en - 1 >= TARGET)
        dn = np.flatnonzero(lo/en - 1 <= STOP)
        fu = int(up[0]) if len(up) else None
        fd = int(dn[0]) if len(dn) else None
        if fd is not None and (fu is None or fd <= fu):   # tie -> stop wins
            res, when = "stop", fd + 1
        elif fu is not None:
            res, when = "win", fu + 1
        else:
            res, when = "timeout", None
        out.append({"symbol": sym, "ts": int(ts), "res": res, "when": when,
                    "peak": float(hi.max()/en - 1), "trough": float(lo.min()/en - 1)})
    return out


def main() -> int:
    P = pd.read_csv(OUT_DIR / "prespike50.csv")
    rows = []
    syms = sorted(P.symbol.unique())
    for k, s in enumerate(syms, 1):
        rows += race(s, P[P.symbol == s])
        if k % 150 == 0:
            print(f"  {k}/{len(syms)} symbols, {len(rows)} races", flush=True)
    R = pd.DataFrame(rows)
    R.to_parquet(OUT_DIR / "bracket.parquet")

    T = pd.read_parquet(OUT_DIR / "tpeak_bands.parquet")[["symbol", "ts", "pct", "month"]]
    D = R.merge(T, on=["symbol", "ts"], how="inner")
    print(f"\n{len(R)} complete races; {len(D)} of them walk-forward scored\n")

    print("=== the two metrics side by side ===")
    old = (R.peak >= TARGET).mean()
    win = (R.res == "win").mean()
    print(f"  touched +10% at any point   {old:>6.1%}   <- what I have been reporting")
    print(f"  WIN under +10%/-5% bracket  {win:>6.1%}   <- what you would have banked")
    print(f"  stopped out                 {(R.res=='stop').mean():>6.1%}")
    print(f"  neither in 24h              {(R.res=='timeout').mean():>6.1%}")
    print(f"  -> {1 - win/old:.0%} of the apparent winners were stopped out first\n")

    print("=== by score band, on the bracket rule ===")
    D["band"] = pd.cut(D.pct, [0, .85, .90, .95, 1.01],
                       labels=["<0.85", "0.85-0.90", "0.90-0.95", "0.95-1.00"])
    print(f"  {'band':<12}{'n':>6}{'WIN':>8}{'wilson':>14}{'stop':>8}{'timeout':>9}{'touched+10%':>13}")
    for b, g in D.groupby("band", observed=True):
        if len(g) < 20:
            continue
        k = int((g.res == "win").sum()); lo, hi = wilson(k, len(g))
        print(f"  {b:<12}{len(g):>6}{k/len(g):>8.1%}"
              f"   [{lo:.0%},{hi:.0%}]".ljust(14)
              + f"{(g.res=='stop').mean():>8.1%}{(g.res=='timeout').mean():>9.1%}"
                f"{(g.peak>=TARGET).mean():>13.1%}")
    print()
    print("=== is the edge still monotone under the real rule? ===")
    hi_b = D[D.pct >= 0.90]; lo_b = D[D.pct < 0.85]
    if len(hi_b) > 20 and len(lo_b) > 20:
        from scipy.stats import fisher_exact
        a, b_ = int((hi_b.res == "win").sum()), len(hi_b)
        c, d_ = int((lo_b.res == "win").sum()), len(lo_b)
        p = fisher_exact([[a, b_-a], [c, d_-c]], alternative="greater")[1]
        print(f"  >=0.90 {a}/{b_}={a/b_:.1%}  vs  <0.85 {c}/{d_}={c/d_:.1%}   fisher p={p:.4f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
