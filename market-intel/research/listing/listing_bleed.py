#!/usr/bin/env python3
"""
§4.35 New-listing bleed: short fresh Binance USDT perps at close of listing day + k, hold H days, with real funding.
Kill criteria: RESEARCH.md §4.35.

    python research/listing/listing_bleed.py
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))

import json

import numpy as np
import pandas as pd

from vss.config import OUT_DIR

DAY = 86_400_000
COST = 0.0018
FIRST = pd.Timestamp("2024-08-11").value // 10**6 // DAY
DEV0, DEV1 = "2025-03", "2026-10"


def boot(x, blk, n=2000, seed=0):
    rng = np.random.default_rng(seed); u = np.unique(blk); idx = [np.flatnonzero(blk == b) for b in u]
    bs = [np.concatenate([idx[i] for i in rng.integers(0, len(u), len(u))]) for _ in range(n)]
    v = [x[b].mean() for b in bs]
    return np.percentile(v, 2.5), np.percentile(v, 97.5)


def trades(D, F, btc, k, H):
    rows = []
    for sym, g in D.groupby("symbol"):
        g = g.sort_values("day").set_index("day")
        if g.index.min() < FIRST:
            continue
        full = g.index[g.bars >= 1380]
        if not len(full):
            continue
        L = full.min(); e, x = L + k, L + k + H
        if e not in g.index or x not in g.index:
            continue
        pe, px = g.close[e], g.close[x]
        hi = g.loc[e+1:x].high.max()
        f = F.get(sym)
        fund = 0.0 if f is None else f[(f.ts > (e + 1)*DAY) & (f.ts <= (x + 1)*DAY)].rate.sum()
        gross = -(px/pe - 1)
        b = btc.get(x, np.nan)/btc.get(e, np.nan) - 1
        rows.append({"symbol": sym, "list_day": L, "entry_day": e, "gross": gross, "fund": fund, "net": gross - COST + fund,
                     "hedged": gross - COST + fund + b - COST, "long": -gross - COST - fund, "mae": hi/pe - 1,
                     "month": pd.to_datetime(e*DAY, unit="ms").strftime("%Y-%m")})
    return pd.DataFrame(rows)


def report(T, col, lab):
    x = T[col].to_numpy(); lo, hi = boot(x, (T.entry_day // 7).to_numpy())
    yrs = T.groupby(T.month.str[:4])[col].mean()
    q = T.groupby(pd.PeriodIndex(T.month, freq="Q"))[col].mean()
    print(f"  {lab:<34} n {len(T):>3}  mean {x.mean()*100:+6.2f}% [{lo*100:+6.2f},{hi*100:+6.2f}]  median {np.median(x)*100:+6.2f}%  win {np.mean(x > 0)*100:3.0f}%  "
          f"quarters+ {(q > 0).sum()}/{len(q)}  " + " ".join(f"{a} {b*100:+.2f}%" for a, b in yrs.items()), flush=True)
    return {"n": len(T), "mean": float(x.mean()), "lo": float(lo), "hi": float(hi), "years": yrs.to_dict(), "q_pos": int((q > 0).sum()), "q": int(len(q))}


def money(T, D, H, lev):
    """$100, 10% margin slot per listing (max 10 open), daily marks, short liquidated on the daily high."""
    px = {s: g.set_index("day") for s, g in D.groupby("symbol")}
    months = sorted(m for m in T.month.unique() if DEV0 <= m < DEV1)
    finals = []
    for i in range(len(months) - 1):
        a = pd.Timestamp(months[i] + "-01").value // 10**6 // DAY; b = a + 61
        eq, cash, open_ = 100.0, 100.0, []
        Tw = T[(T.entry_day >= a) & (T.entry_day < b)].sort_values("entry_day")
        for d in range(a, b + 1):
            for t in Tw[Tw.entry_day == d].itertuples():
                if len(open_) < 10:
                    m = 0.10*eq; cash -= m
                    open_.append({"s": t.symbol, "pe": px[t.symbol].close[d], "m": m, "x": t.entry_day + H, "fund": t.fund/H})
            keep, mtm = [], 0.0
            for p in open_:
                g = px[p["s"]]
                if d not in g.index:
                    keep.append(p); mtm += p["m"]; continue
                liq = p["pe"]*(1 + 1/lev - 0.005)
                if g.high[d] >= liq:
                    continue                                   # margin lost
                val = p["m"]*(1 + lev*(-(g.close[d]/p["pe"] - 1) - COST/2)) + p["m"]*lev*p["fund"]*0  # funding added at exit
                if d >= p["x"] or d == b:
                    cash += max(val + p["m"]*lev*(p["fund"]*min(d - (p["x"] - H), H) - COST/2), 0)
                else:
                    keep.append(p); mtm += max(val, 0)
            open_ = keep; eq = cash + mtm
        finals.append(eq)
    f = np.array(finals)
    return {"median": float(np.median(f)), "ge1100": float(np.mean(f >= 1100)), "min": float(f.min()), "max": float(f.max())}


def main() -> int:
    D = pd.read_parquet(OUT_DIR / "daily_bars_um.parquet")
    Fb = pd.read_parquet(OUT_DIR / "funding_bin.parquet"); F = {s: g for s, g in Fb.groupby("symbol")}
    btc = D[D.symbol == "BTCUSDT"].set_index("day").close.to_dict()
    res = {}
    for k in (1, 3, 7):
        for H in (7, 14, 30):
            T = trades(D, F, btc, k, H)
            dev = T[(T.month >= DEV0) & (T.month < DEV1)]
            print(f"\n=== short at listing+{k}d close, hold {H}d ===  (avg funding to the short over the hold {dev.fund.mean()*100:+.2f}%, "
                  f"median worst rise {dev.mae.median()*100:+.1f}%, {np.mean(dev.mae >= 0.5)*100:.0f}% saw +50%)")
            r = {"dev": report(dev, "net", "DEV net (costs + funding)")}
            r["dev_gross"] = report(dev, "gross", "DEV gross")
            r["dev_hedged"] = report(dev, "hedged", "DEV hedged with long BTC")
            r["dev_long"] = report(dev, "long", "DEV long side (reported only)")
            pre = T[T.month < DEV0]
            if len(pre):
                r["pre"] = report(pre, "net", "2024-08 -> 2025-02 net (reported)")
            on = T[T.month >= DEV1]
            if len(on) >= 3:
                r["octnov"] = report(on, "net", "Oct-Nov 2026 net (reported)")
            if (k, H) == (1, 14):
                for lev in (1, 2, 3):
                    r[f"money_{lev}x"] = mm = money(T, D, H, lev)
                    print(f"  money {lev}x: $100 -> 2 months median ${mm['median']:.0f} (min ${mm['min']:.0f}, max ${mm['max']:.0f}), >= $1,100 in {mm['ge1100']*100:.0f}% of windows")
            res[f"k{k}_H{H}"] = r
    p = res["k1_H14"]["dev"]
    passed = bool(p["lo"] > 0 and all(v > 0 for v in p["years"].values()) and p["q_pos"] >= 0.6*p["q"])
    print("\nVERDICT (k=1, H=14, dev):", "PASS" if passed else "FAIL")
    res["pass"] = passed
    (OUT_DIR / "listing_bleed.json").write_text(json.dumps(res, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
