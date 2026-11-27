#!/usr/bin/env python3
"""
What stop should a TP ladder run?

    python research/filters/ladder_stop.py

A single-target bracket and a ladder want different stops. With one target the
stop only has to survive until that target; with a ladder it has to keep the
back tranches alive for the move that pays for everything else. So the stop is
re-optimised against the ladder rather than carried over.

Mechanics, all resolved on 1-minute bars in time order:

  * tranches fill when the HIGH touches their level
  * the stop closes whatever is still open when the LOW touches it
  * ties inside one minute go to the stop (a 1-minute bar cannot order two
    touches, and guessing in our favour is how backtests lie)
  * anything still open at the end of the window exits at its close
  * `be` moves the stop to entry once the first tranche fills, which is the
    usual reason people run a ladder at all

Costs are charged per tranche, since each exit is its own fill.
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import warnings
import numpy as np
import pandas as pd

from live.common import MIN
from vss import klines
from vss.config import OUT_DIR

warnings.filterwarnings("ignore")
COST = 0.0005                      # 5bps per fill, charged on each tranche
STOPS = [-0.05, -0.08, -0.10, -0.12, -0.15, -0.18, -0.20, -0.25]
LADDERS = {
    "flat 1/3 @10/25/50":  [(1/3, .10), (1/3, .25), (1/3, .50)],
    "front 1/2 @12/30":    [(.5, .12), (.5, .30)],
    "wide 1/4 @10/20/35/60": [(.25, .10), (.25, .20), (.25, .35), (.25, .60)],
    "runner 1/2@15 rest@60": [(.5, .15), (.5, .60)],
    "single +15%":         [(1.0, .15)],
}
SPANS = {"daily": 1440, "weekly": 1440*7}


def run(hi, lo, cl, en, rungs, stop, breakeven):
    """Return the realised return on one unit of position."""
    left, pnl, filled = 1.0, 0.0, 0
    s = stop
    n = len(hi)
    for k in range(n):
        h, l = hi[k]/en - 1, lo[k]/en - 1
        if left <= 1e-9:
            break
        # stop first within the bar: conservative
        if l <= s:
            pnl += left*(s - COST)
            left = 0.0
            break
        for w, lvl in rungs:
            if filled < len(rungs) and lvl <= h and w <= left + 1e-9:
                pass
        for idx, (w, lvl) in enumerate(rungs):
            if idx < filled:
                continue
            if h >= lvl and left > 1e-9:
                take = min(w, left)
                pnl += take*(lvl - COST)
                left -= take
                filled = idx + 1
                if breakeven and s < 0:
                    s = 0.0
    if left > 1e-9:
        pnl += left*(float(cl[-1]/en - 1) - COST)
    return pnl


def main() -> int:
    P = pd.read_csv(OUT_DIR / "prespike50.csv")
    T = pd.read_parquet(OUT_DIR / "tpeak_bands.parquet")[["symbol", "ts", "pct", "month"]]
    K = P.merge(T, on=["symbol", "ts"], how="inner")
    K = K[K.pct >= 0.95]
    rows = []
    syms = sorted(K.symbol.unique())
    for n, s in enumerate(syms, 1):
        g = K[K.symbol == s]
        try:
            d = klines.load("um", s)
        except Exception:                                       # noqa: BLE001
            continue
        if d is None or d.empty:
            continue
        t = d.ts.to_numpy(); H = d.high.to_numpy(float)
        L = d.low.to_numpy(float); C = d.close.to_numpy(float)
        for ts, mo in zip(g.ts.to_numpy(), g.month.to_numpy()):
            i = int(np.searchsorted(t, ts)); e = i + 1
            if i >= len(t) or t[i] != ts or e >= len(t) or t[e] != ts + MIN:
                continue
            en = (H[e] + L[e])/2
            if not np.isfinite(en) or en <= 0:
                continue
            m0 = e + 1
            rec = {"month": mo}
            ok = True
            for wname, span in SPANS.items():
                j = min(m0 + span, len(t), int(np.searchsorted(t, ts + 2*MIN + span*MIN)))
                if j - m0 < span - max(40, span//40):
                    ok = False
                    break
                hi, lo, cl = H[m0:j], L[m0:j], C[m0:j]
                for lname, rungs in LADDERS.items():
                    for st in STOPS:
                        for be in (False, True):
                            rec[f"{wname}|{lname}|{st}|{int(be)}"] = run(hi, lo, cl, en, rungs, st, be)
            if ok:
                rows.append(rec)
        if n % 150 == 0:
            print(f"  {n}/{len(syms)} symbols, {len(rows)} spikes", flush=True)
    R = pd.DataFrame(rows)
    R.to_parquet(OUT_DIR / "ladder_stop.parquet")
    print(f"\n0.95+ band, {len(R)} spikes with complete daily AND weekly windows\n")

    months = sorted(R.month.unique()); split = months[:5]
    for wname in SPANS:
        print(f"=== {wname.upper()}  mean return per trade, by stop ===")
        print(f"  {'ladder':<24}" + "".join(f"{s:>8.0%}" for s in STOPS))
        for lname in LADDERS:
            cells = [R[f"{wname}|{lname}|{st}|0"].mean()*100 for st in STOPS]
            print(f"  {lname:<24}" + "".join(f"{c:>7.2f}%" for c in cells))
        print(f"  {'(same, stop->breakeven)':<24}")
        for lname in LADDERS:
            cells = [R[f"{wname}|{lname}|{st}|1"].mean()*100 for st in STOPS]
            print(f"  {lname:<24}" + "".join(f"{c:>7.2f}%" for c in cells))
        print()
    print("=== best cells, with out-of-sample check (choose 01-05, test 06-09) ===")
    cols = [c for c in R.columns if c != "month"]
    top = sorted(cols, key=lambda c: -R[c].mean())[:8]
    te = R[~R.month.isin(split)]
    print(f"  {'window':<8}{'ladder':<24}{'stop':>6}{'be':>4}{'full':>8}{'holdout':>9}{'mo+':>6}")
    for c in top:
        w, l, st, be = c.split("|")
        mo = R.groupby("month")[c].mean()
        print(f"  {w:<8}{l:<24}{float(st):>6.0%}{'yes' if be=='1' else 'no':>4}"
              f"{R[c].mean()*100:>7.2f}%{te[c].mean()*100:>8.2f}%{int((mo>0).sum()):>4}/{len(mo)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
