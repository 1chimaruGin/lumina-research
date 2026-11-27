#!/usr/bin/env python3
"""
§4.42 Liquidation-cascade fade on the recorded Binance forceOrder feed. Kill criteria: RESEARCH.md §4.42.

    python research/liq/cascade_fade.py
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))

import glob, json

import numpy as np
import pandas as pd

from vss import klines
from vss.config import DATA_DIR, OUT_DIR

MIN, DAY = 60_000, 86_400_000
COST = 0.0018
SPLIT = pd.Timestamp("2026-10-16", tz="UTC").value // 10**6


def boot(x, blk, n=2000, seed=0):
    rng = np.random.default_rng(seed); u, inv = np.unique(blk, return_inverse=True)
    s = np.bincount(inv, x, len(u)); c = np.bincount(inv, None, len(u)); v = []
    for _ in range(n):
        k = rng.integers(0, len(u), len(u)); v.append(s[k].sum()/c[k].sum())
    return np.percentile(v, [2.5, 97.5])


def events() -> pd.DataFrame:
    L = pd.concat([pd.read_parquet(f) for f in sorted(glob.glob(str(DATA_DIR / "live_research/liquidations/*/binance*.parquet")))]).drop_duplicates()
    L = L[L.status == "FILLED"]
    L["usd"] = L.price.astype(float)*L.qty.astype(float); L["m"] = (L.ts // MIN)*MIN
    g = L.groupby(["symbol", "m", "side"]).usd.sum().unstack("side", fill_value=0.0).reset_index()
    g = g.rename(columns={"SELL": "long_liq", "BUY": "short_liq"})
    rows = []
    for sym, e in g.groupby("symbol"):
        e = e[(e.long_liq >= 5e4) | (e.short_liq >= 5e4)]
        if e.empty:
            continue
        d = klines.load("um", sym)
        if d is None or d.empty:
            continue
        t = d.ts.to_numpy(); o = d.open.to_numpy(float); c = d.close.to_numpy(float)
        for r in e.itertuples():
            i = np.searchsorted(t, r.m)
            if i >= len(t) - 61 or t[i] != r.m or t[i+61] - t[i] != 61*MIN:
                continue
            br = c[i]/o[i] - 1
            for side, usd, cond in ((1, r.long_liq, br <= -0.01), (-1, r.short_liq, br >= 0.01)):
                if usd < 5e4 or not cond:
                    continue
                rec = {"symbol": sym, "m": r.m, "side": side, "usd": usd, "bar": br}
                for h in (15, 30, 60):
                    rec[f"r{h}"] = side*(o[i+1+h]/o[i+1] - 1) - COST
                rows.append(rec)
    E = pd.DataFrame(rows).sort_values(["symbol", "m"])
    E["day"] = E.m // DAY; E["half"] = np.where(E.m < SPLIT, "H1", "H2")
    return E


def cooldown(E, thr):
    x = E[E.usd >= thr].sort_values(["symbol", "m"])
    out, last = [], {}
    for r in x.itertuples():
        if r.m - last.get(r.symbol, -10**15) >= 30*MIN:
            out.append(r.Index); last[r.symbol] = r.m
    return x.loc[out]


def rep(x, day, half, lab):
    lo, hi = boot(x, day); hs = pd.Series(x).groupby(half).mean()
    print(f"  {lab:<36} n {len(x):>5}  mean {x.mean()*100:+.3f}% [{lo*100:+.3f},{hi*100:+.3f}]  win {np.mean(x > 0)*100:.0f}%  "
          + " ".join(f"{a} {b*100:+.3f}%" for a, b in hs.items()), flush=True)
    return {"n": len(x), "mean": float(x.mean()), "lo": float(lo), "hi": float(hi), "halves": hs.to_dict()}


def money(x, lev):
    eq = 100.0
    for v in x:
        eq = max(eq + 0.2*eq*lev*max(v, -1/lev), 0.0)
    return eq


def main() -> int:
    E = events()
    E.to_parquet(OUT_DIR / "cascade_events.parquet", index=False)
    print(f"{len(E):,} candidate cascade bars, {E.symbol.nunique()} symbols, {E.day.nunique()} days", flush=True)
    res = {}
    for thr in (5e4, 1e5, 2.5e5):
        X = cooldown(E, thr).sort_values("m")
        print(f"\n=== cascade >= ${thr:,.0f} liquidated in the bar and a >=1% bar against: {len(X):,} events ===")
        for h in (15, 30, 60):
            res[f"t{int(thr)}_h{h}"] = rep(X[f"r{h}"].to_numpy(), X.day.to_numpy(), X.half.to_numpy(), f"all fades, exit +{h} min")
        for s, lab in ((1, "long fades (buy the long wipe)"), (-1, "short fades (sell the squeeze)")):
            Y = X[X.side == s]
            if len(Y):
                res[f"t{int(thr)}_h30_s{s}"] = rep(Y.r30.to_numpy(), Y.day.to_numpy(), Y.half.to_numpy(), lab + ", +30")
        if thr == 1e5:
            print("    money (20% of equity per trade, +30 min): " + "  ".join(f"{l}x ${money(X.r30.to_numpy(), l):.0f}" for l in (1, 3, 5)))
    p = res["t100000_h30"]
    passed = bool(p["lo"] > 0 and all(v > 0 for v in p["halves"].values()))
    print("\nVERDICT (>= $100k, +30 min):", "PASS" if passed else "FAIL")
    res["pass"] = passed
    (OUT_DIR / "cascade_fade.json").write_text(json.dumps(res, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
