#!/usr/bin/env python3
"""
§4.43 Historical cascade fade: 5-min open-interest drop + sharp move as the liquidation proxy. Kill criteria: RESEARCH.md §4.43.

    python research/liq/oi_cascade.py
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))

import glob, json, os

import numpy as np
import pandas as pd

from vss import klines
from vss.config import DATA_DIR, OUT_DIR

MIN, DAY = 60_000, 86_400_000
COST = 0.0018
DEV0, DEV1 = "2025-03", "2026-10"


def boot(x, blk, n=2000, seed=0):
    rng = np.random.default_rng(seed); u, inv = np.unique(blk, return_inverse=True)
    s = np.bincount(inv, x, len(u)); c = np.bincount(inv, None, len(u)); v = []
    for _ in range(n):
        k = rng.integers(0, len(u), len(u)); v.append(s[k].sum()/c[k].sum())
    return np.percentile(v, [2.5, 97.5])


def build() -> pd.DataFrame:
    rows = []
    files = sorted(glob.glob(str(DATA_DIR / "metrics/um/*-metrics.parquet")))
    for n, f in enumerate(files):
        sym = os.path.basename(f).split("-metrics")[0]
        M = pd.read_parquet(f, columns=["ts", "oi"]).dropna().sort_values("ts")
        st = M.ts.to_numpy(); oi = M.oi.to_numpy(float)
        ok = np.r_[False, (np.diff(st) == 5*MIN)] & (oi > 0) & (np.r_[1, oi[:-1]] > 0)
        doi = np.where(ok, oi/np.r_[1, oi[:-1]] - 1, np.nan)
        cand = np.flatnonzero(doi <= -0.02)
        if not len(cand):
            continue
        d = klines.load("um", sym)
        if d is None or d.empty:
            continue
        t = d.ts.to_numpy(); o = d.open.to_numpy(float); c = d.close.to_numpy(float)
        for k in cand:
            E = st[k] + 5*MIN
            i5 = np.searchsorted(t, E - 5*MIN)
            if i5 + 66 >= len(t) or t[i5] != E - 5*MIN or t[i5+66] - t[i5] != 66*MIN:
                continue
            mv = c[i5+4]/o[i5] - 1                     # minutes E-5 .. E-1
            if abs(mv) < 0.02:
                continue
            side = 1 if mv < 0 else -1
            ie = i5 + 6                                 # open of minute E+1
            rows.append({"symbol": sym, "E": E, "doi": doi[k], "mv": mv, "side": side,
                         "r30": side*(o[ie+30]/o[ie] - 1) - COST, "r60": side*(o[ie+60]/o[ie] - 1) - COST})
        if n % 100 == 0:
            print(f"  {n}/{len(files)} symbols, {len(rows):,} candidates", flush=True)
    X = pd.DataFrame(rows)
    X["month"] = pd.to_datetime(X.E, unit="ms").dt.strftime("%Y-%m"); X["day"] = X.E // DAY
    return X


def cooldown(X):
    X = X.sort_values(["symbol", "E"]); keep, last = [], {}
    for r in X.itertuples():
        if r.E - last.get(r.symbol, -10**15) >= 60*MIN:
            keep.append(r.Index); last[r.symbol] = r.E
    return X.loc[keep].sort_values("E")


def rep(D, col, lab):
    x = D[col].to_numpy(); lo, hi = boot(x, D.day.to_numpy())
    ys = D.groupby(D.month.str[:4])[col].mean(); m = D.groupby("month")[col].mean()
    print(f"  {lab:<44} n {len(x):>6}  mean {x.mean()*100:+.3f}% [{lo*100:+.3f},{hi*100:+.3f}]  win {np.mean(x > 0)*100:.0f}%  months+ {(m > 0).sum()}/{len(m)}  "
          + " ".join(f"{a} {b*100:+.3f}%" for a, b in ys.items()), flush=True)
    return {"n": len(x), "mean": float(x.mean()), "lo": float(lo), "hi": float(hi), "years": ys.to_dict(), "m_pos": int((m > 0).sum()), "m": int(len(m))}


def money(D, col, lev):
    months = sorted(m for m in D.month.unique() if DEV0 <= m < DEV1); out = []
    for i in range(len(months) - 1):
        eq = 100.0
        for v in D[D.month.isin(months[i:i+2])][col].to_numpy():
            eq = max(eq + 0.2*eq*lev*max(v, -1/lev), 0.0)
        out.append(eq)
    return float(np.median(out)), float(np.mean(np.array(out) >= 1100))


def sanity(X):
    fs = sorted(glob.glob(str(DATA_DIR / "live_research/liquidations/*/binance*.parquet")))
    L = pd.concat([pd.read_parquet(f) for f in fs]).drop_duplicates()
    L["usd"] = L.price*L.qty; L["m"] = (L.ts // MIN)*MIN
    g = L.groupby(["symbol", "m"]).usd.sum()
    ov = X[(X.E >= L.ts.min()) & (X.E <= L.ts.max())]
    hit = [sum(g.get((r.symbol, r.E + j*MIN), 0.0) for j in range(-10, 6)) >= 1e5 for r in ov.itertuples()]
    print(f"  sanity: {len(ov)} proxy events overlap the recorded feed; {np.mean(hit)*100 if hit else float('nan'):.0f}% have >= $100k recorded liquidations within -10/+5 min")


def main() -> int:
    f = OUT_DIR / "oi_cascade_rows.parquet"
    X = pd.read_parquet(f) if f.exists() else build()
    X.to_parquet(f, index=False)
    res = {}
    for th_oi, th_mv in ((-0.03, 0.02), (-0.02, 0.02), (-0.05, 0.02), (-0.03, 0.03)):
        Y = cooldown(X[(X.doi <= th_oi) & (X.mv.abs() >= th_mv)])
        lab = f"oi{th_oi}_mv{th_mv}"
        print(f"\n=== OI drop <= {th_oi*100:.0f}% and |move| >= {th_mv*100:.0f}% : {len(Y):,} events ===")
        if lab == "oi-0.03_mv0.02":
            sanity(Y)
        for name, msk in (("DEV", (Y.month >= DEV0) & (Y.month < DEV1)), ("PRE 2024-08 -> 2025-02", Y.month < DEV0), ("OCT 2026", Y.month >= DEV1)):
            D = Y[msk]
            if len(D) < 5:
                continue
            for col in ("r60", "r30"):
                res[f"{lab}_{name[:3]}_{col}"] = rep(D, col, f"{name} exit +{col[1:]} min")
            if name == "DEV":
                for s, sl in ((1, "buy long wipes"), (-1, "sell short squeezes")):
                    res[f"{lab}_DEV_r60_s{s}"] = rep(D[D.side == s], "r60", f"  {sl}, +60")
                if lab == "oi-0.03_mv0.02":
                    print("    money +60 (median $, share >= $1,100): " + "  ".join(f"{l}x {money(D, 'r60', l)}" for l in (1, 3, 5)))
    p = res["oi-0.03_mv0.02_DEV_r60"]
    passed = bool(p["lo"] > 0 and all(v > 0 for v in p["years"].values()) and p["m_pos"] >= 0.6*p["m"])
    print("\nVERDICT (OI <= -3%, |move| >= 2%, +60 min, dev):", "PASS" if passed else "FAIL")
    res["pass"] = passed
    (OUT_DIR / "oi_cascade.json").write_text(json.dumps(res, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
