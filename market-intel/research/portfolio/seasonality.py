#!/usr/bin/env python3
"""§4.51 Hour-of-day seasonality, walk-forward on the trailing 90 days. Kill criteria: RESEARCH.md §4.51."""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))
import json
import numpy as np
import pandas as pd
from intraday_reversal import hourly, stats
from vss.config import OUT_DIR

DAY = 86_400_000
COST = 0.0010
DEV0, DEV1 = "2025-03", "2026-10"


def run(ret: pd.Series, tcut: float):
    r = ret.dropna()
    hod = r.index % 24
    days = r.index // 24
    out = []
    pos_prev = 0.0
    for d in np.unique(days):
        if d - days.min() < 90:
            continue
        past = r[(days >= d - 90) & (days < d)]
        g = past.groupby(past.index % 24)
        t = g.mean()/(g.std()/np.sqrt(g.count()))
        today = r[days == d]
        pnl, cost, nq = 0.0, 0.0, int((t.abs() >= tcut).sum())
        for h, x in today.items():
            pos = 1.0 if t.get(h % 24, 0) >= tcut else (-1.0 if t.get(h % 24, 0) <= -tcut else 0.0)
            cost += COST*abs(pos - pos_prev); pnl += pos*x; pos_prev = pos
        out.append({"day": d, "net": pnl - cost, "gross": pnl, "nq": nq})
    B = pd.DataFrame(out).set_index("day")
    B["month"] = pd.to_datetime(B.index*DAY, unit="ms").strftime("%Y-%m")
    return B


def main() -> int:
    P1, C59, QV = hourly()
    fwd = P1.shift(-1)/P1 - 1
    age = P1.notna().cumsum()
    elig = (age >= 720) & (QV.shift(1).rolling(24, min_periods=20).sum() >= 2e7) & fwd.notna()
    basket = fwd.where(elig).mean(axis=1)
    res = {}
    for name, series in (("basket", basket), ("BTC", fwd["BTCUSDT"])):
        for tcut in (2.0, 1.5):
            B = run(series, tcut)
            lab = f"{name}_t{tcut}"
            print(f"\n=== {lab}: hours qualifying per day median {B.nq.median():.0f} ===")
            for per, msk in (("DEV", (B.month >= DEV0) & (B.month < DEV1)), ("PRE", B.month < DEV0), ("OCT-NOV", B.month >= DEV1)):
                if msk.sum() >= 10:
                    res[f"{lab}_{per}"] = stats(B[msk], "net", f"{per} net")
                    stats(B[msk], "gross", f"{per} gross")
    p = res["basket_t2.0_DEV"]
    passed = bool(p["lo"] > 0 and p["sharpe"] >= 1.5 and all(v > 0 for v in p["years"].values()))
    print("\nVERDICT (basket, t>=2, dev):", "PASS" if passed else "FAIL")
    res["pass"] = passed
    (OUT_DIR / "seasonality.json").write_text(json.dumps(res, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
