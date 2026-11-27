#!/usr/bin/env python3
"""
§4.39 Post-settlement fade: after a settlement with |r(T)| >= theta, take the paying side at the open of T+1m,
close at T+30m (T+10, T+60 reported). No funding owed. Kill criteria: RESEARCH.md §4.39.

    python research/carry/post_settlement.py
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))

import json

import numpy as np
import pandas as pd

from settlement_snipe import boot, FEE, MIN, DAY
from vss import klines
from vss.config import OUT_DIR

DEV0, DEV1 = "2025-03", "2026-10"
EXITS = (10, 30, 60)


def build() -> pd.DataFrame:
    F = pd.read_parquet(OUT_DIR / "funding_bin.parquet")
    rows = []
    for n, (sym, f) in enumerate(F.groupby("symbol")):
        f = f.sort_values("ts")
        T = (f.ts.to_numpy() // MIN)*MIN; r = f.rate.to_numpy(); ih = f.interval_h.to_numpy()
        g = np.abs(r) >= 0.0005
        if not g.any():
            continue
        d = klines.load("um", sym)
        if d is None or d.empty:
            continue
        t = d.ts.to_numpy(); o = d.open.to_numpy(float); h = d.high.to_numpy(float); l = d.low.to_numpy(float)
        qv = d.quote_volume.to_numpy(float)
        for i in np.flatnonzero(g):
            side = np.sign(r[i])                     # paying side: long if r > 0
            ia = np.searchsorted(t, T[i] + MIN)
            if ia >= len(t) or t[ia] != T[i] + MIN or ia < 60:
                continue
            rec = {"symbol": sym, "T": T[i], "rate": r[i], "side": side, "interval_h": ih[i], "qv60": qv[ia-60:ia].sum()}
            for b in EXITS:
                ib = np.searchsorted(t, T[i] + b*MIN)
                if ib >= len(t) or t[ib] != T[i] + b*MIN or ib - ia != b - 1:
                    rec[f"px{b}"] = np.nan; rec[f"ad{b}"] = np.nan; continue
                rec[f"px{b}"] = side*(o[ib]/o[ia] - 1)
                rec[f"ad{b}"] = (1 - l[ia:ib].min()/o[ia]) if side > 0 else (h[ia:ib].max()/o[ia] - 1)
            rows.append(rec)
        if n % 100 == 0:
            print(f"  {n} symbols, {len(rows):,} settlements", flush=True)
    X = pd.DataFrame(rows)
    X["month"] = pd.to_datetime(X["T"], unit="ms").dt.strftime("%Y-%m"); X["day"] = X["T"] // DAY
    return X


def report(D, col, lab):
    x = D[col].to_numpy(); lo, hi = boot(x, D.day.to_numpy())
    yrs = D.groupby(D.month.str[:4])[col].mean(); m = D.groupby("month")[col].mean()
    print(f"  {lab:<40} n {len(x):>6}  mean {x.mean()*100:+.3f}% [{lo*100:+.3f},{hi*100:+.3f}]  win {np.mean(x > 0)*100:.0f}%  months+ {(m > 0).sum()}/{len(m)}  "
          + " ".join(f"{a} {b*100:+.3f}%" for a, b in yrs.items()), flush=True)
    return {"n": len(x), "mean": float(x.mean()), "lo": float(lo), "hi": float(hi), "years": yrs.to_dict(), "m_pos": int((m > 0).sum()), "m": int(len(m))}


def money(D, lev, hold=30):
    finals = []
    months = sorted(m for m in D.month.unique() if DEV0 <= m < DEV1)
    for i in range(len(months) - 1):
        W = D[D.month.isin(months[i:i+2])].sort_values("T")
        eq, open_ = 100.0, []
        for r in W.itertuples():
            open_ = [p for p in open_ if p > r.T]
            if len(open_) >= 5:
                continue
            m = 0.20*eq
            eq = max(eq + (-m if r.adv >= 1/lev - 0.005 else m*lev*r.net), 0.0); open_.append(r.T + hold*MIN)
            if eq <= 0:
                break
        finals.append(eq)
    f = np.array(finals)
    return {"median": float(np.median(f)), "ge1100": float(np.mean(f >= 1100)), "min": float(f.min()), "max": float(f.max())}


def main() -> int:
    f = OUT_DIR / "post_settlement_rows.parquet"
    X = pd.read_parquet(f) if f.exists() else build()
    X.to_parquet(f, index=False)
    res = {}
    periods = {"DEV 2025-03 -> 2026-09": (X.month >= DEV0) & (X.month < DEV1), "PRE 2024-08 -> 2025-02": X.month < DEV0, "OCT 2026": X.month >= DEV1}
    for theta in (0.0005, 0.0010, 0.0030):
        S = X[X.rate.abs() >= theta]
        print(f"\n=== theta {theta*100:.2f}% ===")
        for b in EXITS:
            for lab, msk in periods.items():
                D = S[msk.loc[S.index]].dropna(subset=[f"px{b}"]).copy()
                if not len(D):
                    continue
                for slip in (0.0010, 0.0030):
                    if slip == 0.0030 and not lab.startswith("DEV"):
                        continue
                    D["net"] = D[f"px{b}"] - FEE - slip
                    res[f"th{theta}_x{b}_{lab[:3]}_s{slip}"] = report(D, "net", f"exit T+{b} {lab} @ slip {slip*100:.2f}%")
                if theta == 0.0010 and b == 30 and lab.startswith("DEV"):
                    D["gross"] = D[f"px{b}"]; report(D, "gross", "  gross price move")
                    for q in (0, 1e5, 1e6):
                        Q = D[D.qv60 >= q]; Q = Q.assign(net=Q[f"px{b}"] - FEE - 0.0010)
                        report(Q, "net", f"  hour-before volume >= ${q:,.0f}")
                    D["net"] = D[f"px{b}"] - FEE - 0.0010; D["adv"] = D[f"ad{b}"]
                    for lev in (1, 2, 3):
                        res[f"money_{lev}x"] = mm = money(D, lev)
                        print(f"    money {lev}x: $100 -> 2 months median ${mm['median']:.0f} (min ${mm['min']:.0f}, max ${mm['max']:.0f}), >= $1,100 in {mm['ge1100']*100:.0f}%")
    p = res["th0.001_x30_DEV_s0.001"]; q = res["th0.001_x30_DEV_s0.003"]; pre = res["th0.001_x30_PRE_s0.001"]; octo = res["th0.001_x30_OCT_s0.001"]
    passed = bool(p["lo"] > 0 and all(v > 0 for v in p["years"].values()) and p["m_pos"] >= 0.6*p["m"] and q["mean"] > 0
                  and pre["mean"] > 0 and pre["lo"] > 0 and octo["mean"] > 0)
    print("\nVERDICT (theta 0.10%, T+1 -> T+30):", "PASS" if passed else "FAIL")
    res["pass"] = passed
    (OUT_DIR / "post_settlement.json").write_text(json.dumps(res, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
