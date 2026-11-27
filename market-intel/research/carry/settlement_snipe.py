#!/usr/bin/env python3
"""
§4.38 Funding-settlement snipe: gate on the previous settlement's |rate| >= theta, take the paid side from T-30m to T+30m,
receive/pay the actual rate at T. Kill criteria: RESEARCH.md §4.38.

    python research/carry/settlement_snipe.py
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))

import json

import numpy as np
import pandas as pd

from vss import klines
from vss.config import OUT_DIR

MIN, DAY = 60_000, 86_400_000
FEE = 0.0008
DEV0, DEV1 = "2025-03", "2026-10"
WINDOWS = [(-30, 30), (-60, 0), (-10, 10), (-30, 120)]


def boot(x, blk, n=2000, seed=0):
    rng = np.random.default_rng(seed); u, inv = np.unique(blk, return_inverse=True)
    sums = np.bincount(inv, x, len(u)); cnt = np.bincount(inv, None, len(u))
    v = []
    for _ in range(n):
        k = rng.integers(0, len(u), len(u)); v.append(sums[k].sum()/cnt[k].sum())
    return np.percentile(v, [2.5, 97.5])


def build() -> pd.DataFrame:
    F = pd.read_parquet(OUT_DIR / "funding_bin.parquet")
    rows = []
    for n, (sym, f) in enumerate(F.groupby("symbol")):
        f = f.sort_values("ts")
        T = (f.ts.to_numpy() // MIN)*MIN; r = f.rate.to_numpy(); prev = np.r_[np.nan, r[:-1]]
        g = np.abs(prev) >= 0.0005
        if not g.any():
            continue
        d = klines.load("um", sym)
        if d is None or d.empty:
            continue
        t = d.ts.to_numpy(); o = d.open.to_numpy(float); h = d.high.to_numpy(float); l = d.low.to_numpy(float)
        for i in np.flatnonzero(g):
            side = -np.sign(prev[i])                  # +1 long, -1 short
            rec = {"symbol": sym, "T": T[i], "prev": prev[i], "rate": r[i], "side": side}
            for a, b in WINDOWS:
                ia = np.searchsorted(t, T[i] + a*MIN); ib = np.searchsorted(t, T[i] + b*MIN)
                if ia >= len(t) or ib >= len(t) or t[ia] != T[i] + a*MIN or t[ib] != T[i] + b*MIN or ib - ia != b - a:
                    rec[f"px{a}_{b}"] = np.nan; continue
                ret = o[ib]/o[ia] - 1
                adverse = (h[ia:ib].max()/o[ia] - 1) if side < 0 else (1 - l[ia:ib].min()/o[ia])
                fund = -side*r[i] if b >= 0 else 0.0
                rec[f"px{a}_{b}"] = side*ret; rec[f"fd{a}_{b}"] = fund; rec[f"ad{a}_{b}"] = adverse
            rows.append(rec)
        if n % 100 == 0:
            print(f"  {n} symbols, {len(rows):,} candidate settlements", flush=True)
    X = pd.DataFrame(rows)
    X["month"] = pd.to_datetime(X["T"], unit="ms").dt.strftime("%Y-%m"); X["day"] = X["T"] // DAY
    return X


def money(X, col, lev):
    finals = []
    months = sorted(m for m in X.month.unique() if DEV0 <= m < DEV1)
    for i in range(len(months) - 1):
        W = X[X.month.isin(months[i:i+2])].sort_values("T")
        eq, open_ = 100.0, []
        for r in W.itertuples():
            open_ = [p for p in open_ if p > r.T]
            if len(open_) >= 5:
                continue
            m = 0.20*eq
            pnl = -m if getattr(r, "adv") >= 1/lev - 0.005 else m*lev*getattr(r, col)
            eq = max(eq + pnl, 0.0); open_.append(r.T + 60*MIN)
            if eq <= 0:
                break
        finals.append(eq)
    f = np.array(finals)
    return {"median": float(np.median(f)), "ge1100": float(np.mean(f >= 1100)), "min": float(f.min()), "max": float(f.max())}


def report(X, col, lab):
    x = X[col].to_numpy(); lo, hi = boot(x, X.day.to_numpy())
    yrs = X.groupby(X.month.str[:4])[col].mean(); m = X.groupby("month")[col].mean()
    print(f"  {lab:<44} n {len(x):>6}  mean {x.mean()*100:+.3f}% [{lo*100:+.3f},{hi*100:+.3f}]  win {np.mean(x > 0)*100:.0f}%  months+ {(m > 0).sum()}/{len(m)}  "
          + " ".join(f"{a} {b*100:+.3f}%" for a, b in yrs.items()), flush=True)
    return {"n": len(x), "mean": float(x.mean()), "lo": float(lo), "hi": float(hi), "years": yrs.to_dict(), "m_pos": int((m > 0).sum()), "m": int(len(m))}


def main() -> int:
    f = OUT_DIR / "settlement_snipe_rows.parquet"
    X = pd.read_parquet(f) if f.exists() else build()
    X.to_parquet(f, index=False)
    res = {}
    for theta in (0.0005, 0.0010, 0.0030):
        S = X[X.prev.abs() >= theta]
        dev = S[(S.month >= DEV0) & (S.month < DEV1)]
        print(f"\n=== theta {theta*100:.2f}%: {len(dev):,} dev trades, {dev.day.nunique()} days, {dev.symbol.nunique()} symbols; "
              f"next rate same sign as gate {np.mean(np.sign(dev.rate) == np.sign(dev.prev))*100:.0f}%, mean |rate| received {(-dev.side*dev.rate).mean()*100:+.3f}% ===")
        for a, b in WINDOWS:
            k = f"{a}_{b}"; D = dev.dropna(subset=[f"px{k}"]).copy()
            for slip in (0.0010, 0.0030):
                D["net"] = D[f"px{k}"] + D[f"fd{k}"] - FEE - slip
                r = report(D, "net", f"T{a:+d}/T{b:+d} net @ slip {slip*100:.2f}%")
                res[f"th{theta}_{k}_s{slip}"] = r
            D["pxonly"] = D[f"px{k}"]
            res[f"th{theta}_{k}_price"] = report(D, "pxonly", f"T{a:+d}/T{b:+d} price move only (paid side)")
            if theta == 0.0010 and k == "-30_30":
                D["net"] = D[f"px{k}"] + D[f"fd{k}"] - FEE - 0.0010; D["adv"] = D[f"ad{k}"]
                for lev in (1, 2, 3):
                    res[f"money_{lev}x"] = mm = money(D, "net", lev)
                    print(f"    money {lev}x: $100 -> 2 months median ${mm['median']:.0f} (min ${mm['min']:.0f}, max ${mm['max']:.0f}), >= $1,100 in {mm['ge1100']*100:.0f}%")
        on = S[S.month >= DEV1].dropna(subset=["px-30_30"]).copy()
        if len(on):
            on["net"] = on["px-30_30"] + on["fd-30_30"] - FEE - 0.0010
            res[f"th{theta}_octnov"] = report(on, "net", "Oct 2026 T-30/T+30 net (reported)")
    p, q = res["th0.001_-30_30_s0.001"], res["th0.001_-30_30_s0.003"]
    passed = bool(p["lo"] > 0 and all(v > 0 for v in p["years"].values()) and p["m_pos"] >= 0.6*p["m"] and q["mean"] > 0)
    print("\nVERDICT (theta 0.10%, T-30/T+30, dev):", "PASS" if passed else "FAIL")
    res["pass"] = passed
    (OUT_DIR / "settlement_snipe.json").write_text(json.dumps(res, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
