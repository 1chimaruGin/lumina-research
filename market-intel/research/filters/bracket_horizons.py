#!/usr/bin/env python3
"""
Bracket expectancy on the DAILY and WEEKLY horizons, stops out to -20%.

    python research/filters/bracket_horizons.py

Same first-touch race as bracket_eval.py -- target before stop, ties inside a
minute given to the stop -- run over two windows:

    daily    24h, the window everything has been measured on
    weekly   7 days, because 72% of eventual 50%+ runners peak on days 4-7

An unresolved trade exits at the close of its window, so the weekly column is
not a free option: it also holds losers four days longer.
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
DAY_MIN, WEEK_MIN = 1440, 1440*7
TGT = [0.10, 0.15, 0.20, 0.25, 0.30, 0.50]
STP = [-0.05, -0.08, -0.10, -0.12, -0.15, -0.20]
COST = 0.0010


def race_one(hi, lo, cl, en, tgt, stp):
    up = np.flatnonzero(hi/en - 1 >= tgt)
    dn = np.flatnonzero(lo/en - 1 <= stp)
    fu = int(up[0]) if len(up) else None
    fd = int(dn[0]) if len(dn) else None
    if fd is not None and (fu is None or fd <= fu):
        return stp
    if fu is not None:
        return tgt
    return float(cl[-1]/en - 1)


def main() -> int:
    P = pd.read_csv(OUT_DIR / "prespike50.csv")
    T = pd.read_parquet(OUT_DIR / "tpeak_bands.parquet")[["symbol", "ts", "pct", "month"]]
    K = P.merge(T, on=["symbol", "ts"], how="inner")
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
        for ts, pct, mo in zip(g.ts.to_numpy(), g.pct.to_numpy(), g.month.to_numpy()):
            i = int(np.searchsorted(t, ts)); e = i + 1
            if i >= len(t) or t[i] != ts or e >= len(t) or t[e] != ts + MIN:
                continue
            en = (H[e] + L[e])/2
            if not np.isfinite(en) or en <= 0:
                continue
            m0 = e + 1
            rec = {"pct": float(pct), "month": mo}
            ok = True
            for tag, span in (("d", DAY_MIN), ("w", WEEK_MIN)):
                j = min(m0 + span, len(t),
                        int(np.searchsorted(t, ts + 2*MIN + span*MIN)))
                if j - m0 < span - max(40, span//40):      # window must be essentially whole
                    ok = False
                    break
                hi, lo, cl = H[m0:j], L[m0:j], C[m0:j]
                for tg in TGT:
                    for st in STP:
                        rec[f"{tag}_{tg}_{st}"] = race_one(hi, lo, cl, en, tg, st)
            if ok:
                rows.append(rec)
        if n % 150 == 0:
            print(f"  {n}/{len(syms)} symbols, {len(rows)} spikes with BOTH windows", flush=True)
    R = pd.DataFrame(rows)
    R.to_parquet(OUT_DIR / "bracket_horizons.parquet")
    print(f"\n{len(R)} spikes with a complete 24h AND 7d window\n")

    for name, m in (("0.95-1.00", R.pct >= .95), ("0.90-0.95", (R.pct >= .90) & (R.pct < .95)),
                    ("0.85-0.90", (R.pct >= .85) & (R.pct < .90)), ("<0.85", R.pct < .85)):
        B = R[m]
        if len(B) < 40:
            continue
        print(f"=== band {name}   n={len(B)} ===")
        for tag, lbl in (("d", "DAILY  24h"), ("w", "WEEKLY  7d")):
            print(f"  {lbl}   net EV %, target down the side, stop across")
            print("   target |" + "".join(f"{s:>9.0%}" for s in STP))
            for tg in TGT:
                cells = [(B[f'{tag}_{tg}_{st}'].mean() - COST)*100 for st in STP]
                print(f"   {tg:>6.0%} |" + "".join(f"{c:>8.2f}%" for c in cells))
            print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
