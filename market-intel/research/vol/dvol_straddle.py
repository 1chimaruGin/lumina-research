#!/usr/bin/env python3
"""§4.63 DVOL-timed BTC perp straddle. Kill criteria: RESEARCH.md §4.63."""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
import json, time, urllib.request
import numpy as np
import pandas as pd
from vss import klines
from vss.config import OUT_DIR

MIN, HR, DAY = 60_000, 3_600_000, 86_400_000
FEE, SLIP = 0.0005, 0.0005
DEV0, DEV1 = "2025-03", "2026-10"


def dvol() -> pd.Series:
    f = OUT_DIR / "dvol_btc.parquet"
    if f.exists():
        return pd.read_parquet(f).set_index("ts").dvol
    out, t = [], 1722470400000
    end = int(time.time()*1000)
    while t < end:
        u = (f"https://www.deribit.com/api/v2/public/get_volatility_index_data?currency=BTC&start_timestamp={t}"
             f"&end_timestamp={min(t + 30*DAY, end)}&resolution=3600")
        x = json.loads(urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "research-client"}), timeout=30).read())["result"]["data"]
        out += [(r[0], r[4]) for r in x]; t += 30*DAY; time.sleep(0.5)
    S = pd.DataFrame(out, columns=["ts", "dvol"]).drop_duplicates("ts").sort_values("ts")
    S.to_parquet(f, index=False)
    return S.set_index("ts").dvol


def straddle(o, h, l, c, k, trail):
    p0 = o[0]; up, dn = p0*(1 + k), p0*(1 - k)
    for j in range(len(o)):
        hu, hd = h[j] >= up, l[j] <= dn
        if hu and hd:
            return -2*k - 2*FEE - 2*SLIP, 2*k
        if hu or hd:
            side = 1 if hu else -1; fill = (up if hu else dn)*(1 + side*SLIP)
            best = fill; mae = 0.0
            for m in range(j + 1, len(o)):
                if side > 0:
                    best = max(best, h[m]); stop = best*(1 - trail); mae = max(mae, 1 - l[m]/fill)
                    if l[m] <= stop:
                        return stop*(1 - SLIP)/fill - 1 - 2*FEE, mae
                else:
                    best = min(best, l[m]); stop = best*(1 + trail); mae = max(mae, h[m]/fill - 1)
                    if h[m] >= stop:
                        return -(stop*(1 + SLIP)/fill - 1) - 2*FEE, mae
            return side*(c[-1]/fill - 1) - 2*FEE, mae
    return 0.0, 0.0


def boot_wk(x, wk, n=2000, seed=0):
    rng = np.random.default_rng(seed); u, inv = np.unique(wk, return_inverse=True)
    s = np.bincount(inv, x, len(u)); cnt = np.bincount(inv, None, len(u))
    v = [s[k].sum()/cnt[k].sum() for k in (rng.integers(0, len(u), len(u)) for _ in range(n))]
    return np.percentile(v, [2.5, 97.5])


def main() -> int:
    V = dvol()
    b = klines.load("um", "BTCUSDT"); t = b.ts.to_numpy(); o, h, l, c = (b[x].to_numpy(float) for x in ("open", "high", "low", "close"))
    hr = b[b.ts % HR == 0].set_index("ts").close.astype(float)
    rv7 = np.log(hr).diff().rolling(168, min_periods=150).std()*np.sqrt(24*365)*100
    rows = []
    for d0 in range(int(t[0] // DAY) + 91, int(t[-1] // DAY)):
        T = d0*DAY; i = np.searchsorted(t, T)
        if i + 1440 > len(t) or t[i] != T or t[i + 1439] - T != 1439*MIN:
            continue
        past = V[(V.index >= T - 90*DAY) & (V.index <= T)]
        if len(past) < 24*60 or V.index.max() < T:
            continue
        pct = (past < past.iloc[-1]).mean(); iv = past.iloc[-1]; rv = rv7.get(T - HR, np.nan)
        rec = {"day": d0, "dvol_pct": pct, "ivrv": iv/rv if rv and np.isfinite(rv) else np.nan, "absret": abs(c[i + 1439]/o[i] - 1)}
        for k in (0.005, 0.01, 0.02):
            r, mae = straddle(o[i:i+1440], h[i:i+1440], l[i:i+1440], c[i:i+1440], k, 0.01)
            rec[f"r{k}"] = r; rec[f"mae{k}"] = mae
        rows.append(rec)
    X = pd.DataFrame(rows); X["month"] = pd.to_datetime(X.day*DAY, unit="ms").dt.strftime("%Y-%m"); X["wk"] = X.day // 7
    X.to_parquet(OUT_DIR / "dvol_straddle.parquet", index=False)
    res = {}
    for per, msk in (("DEV", (X.month >= DEV0) & (X.month < DEV1)), ("PRE", X.month < DEV0), ("OCT-NOV", X.month >= DEV1)):
        D = X[msk]
        if len(D) < 20:
            continue
        print(f"\n=== {per}: {len(D)} days ===  |BTC day move| all {D.absret.mean()*100:.2f}%  compressed(≤20%) {D[D.dvol_pct <= 0.2].absret.mean()*100:.2f}%  "
              f"IV/RV<0.8 {D[D.ivrv < 0.8].absret.mean()*100:.2f}%")
        for k in (0.01, 0.005, 0.02):
            c_ = f"r{k}"
            for lab, m in (("all days", np.ones(len(D), bool)), ("DVOL bottom 20%", (D.dvol_pct <= 0.2).to_numpy()),
                           ("DVOL bottom 10%", (D.dvol_pct <= 0.1).to_numpy()), ("IV/RV < 0.8", (D.ivrv < 0.8).to_numpy())):
                x = D[c_].to_numpy()[m]
                if len(x) < 10:
                    continue
                lo, hi = boot_wk(x, D.wk.to_numpy()[m]); ys = pd.Series(x).groupby(D.month.str[:4].to_numpy()[m]).mean()
                res[f"{per}_{k}_{lab}"] = {"n": len(x), "mean": float(x.mean()), "lo": float(lo), "hi": float(hi), "years": ys.to_dict()}
                print(f"  k {k*100:.1f}%  {lab:<16} n {len(x):>4}  mean/day {x.mean()*100:+.3f}% [{lo*100:+.3f},{hi*100:+.3f}]  win {np.mean(x > 0)*100:.0f}%  "
                      + " ".join(f"{a} {b*100:+.3f}%" for a, b in ys.items()), flush=True)
    D = X[(X.month >= DEV0) & (X.month < DEV1)]; m = (D.dvol_pct <= 0.2).to_numpy()
    diff = D["r0.01"].to_numpy()[m].mean() - D["r0.01"].to_numpy().mean()
    # lower bound of compressed - all via week bootstrap of the compressed-minus-mean series
    adj = D["r0.01"].to_numpy()[m] - D["r0.01"].to_numpy().mean(); dlo, dhi = boot_wk(adj, D.wk.to_numpy()[m])
    print(f"\n  compressed - all days (k 1%): {diff*100:+.3f} pp [{dlo*100:+.3f},{dhi*100:+.3f}]")
    for lev in (5, 10):
        x = D["r0.01"].to_numpy()[m]; mae = D["mae0.01"].to_numpy()[m]
        x = np.where(mae >= 1/lev - 0.005, -1/lev, x)*lev
        Dm = D[m].assign(lr=x); mo = sorted(Dm.month.unique())
        f = [100*np.prod(np.maximum(1 + Dm[Dm.month.isin(mo[i:i+2])].lr.to_numpy(), 0)) for i in range(len(mo) - 1)]
        print(f"  money {lev}x, compressed days only (full equity per trade): two-month median ${np.median(f):.0f}, >= $1,100 {np.mean(np.array(f) >= 1100)*100:.0f}%, worst ${min(f):.0f}, best ${max(f):.0f}")
    p = res["DEV_0.01_DVOL bottom 20%"]
    passed = bool(p["lo"] > 0 and all(v > 0 for v in p["years"].values()) and diff >= 0.003 and dlo > 0)
    print("\nVERDICT (k 1%, DVOL bottom 20%, dev):", "PASS" if passed else "FAIL")
    res["pass"] = passed
    (OUT_DIR / "dvol_straddle.json").write_text(json.dumps(res, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
