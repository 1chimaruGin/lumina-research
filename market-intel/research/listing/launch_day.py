#!/usr/bin/env python3
"""§4.56 Launch-day behaviour of new Binance perps (short from launch + 15 min, exit + 24 h). Kill criteria: RESEARCH.md §4.56."""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))
import json
import numpy as np
import pandas as pd
from listing_bleed import boot, FIRST
from vss import klines
from vss.config import OUT_DIR

MIN, DAY = 60_000, 86_400_000
COST = 0.0008 + 0.0030
DEV0, DEV1 = "2025-03", "2026-10"
ENTRIES = (5, 15, 60)
EXITS = {"1h": 60, "4h": 240, "24h": 1440, "72h": 4320}


def main() -> int:
    D = pd.read_parquet(OUT_DIR / "daily_bars_um.parquet")
    syms = D.groupby("symbol").day.min()
    syms = syms[syms >= FIRST].index.tolist()
    Fb = pd.read_parquet(OUT_DIR / "funding_bin.parquet"); F = {s: g for s, g in Fb.groupby("symbol")}
    rows = []
    for s in syms:
        d = klines.load("um", s)
        if d is None or len(d) < 4500:
            continue
        t = d.ts.to_numpy(); o = d.open.to_numpy(float); h = d.high.to_numpy(float); l = d.low.to_numpy(float)
        L = t[0]
        rec = {"symbol": s, "launch": int(L)}
        for e in ENTRIES:
            ie = np.searchsorted(t, L + e*MIN)
            if ie >= len(t):
                continue
            pe = o[ie]
            for name, hmin in EXITS.items():
                ix = np.searchsorted(t, t[ie] + hmin*MIN)
                if ix >= len(t) or t[ix] - t[ie] > (hmin + 60)*MIN:
                    continue
                hi = h[ie:ix].max(); lo = l[ie:ix].min()
                f = F.get(s); fund = 0.0 if f is None else f[(f.ts > t[ie]) & (f.ts <= t[ix])].rate.sum()
                short = -(o[ix]/pe - 1) + fund - COST
                if hi >= 2*pe:
                    short = -1.0                                   # 1x short liquidated
                long = (o[ix]/pe - 1) - fund - COST
                if lo <= 0.0*pe:
                    long = -1.0
                rec[f"s{e}_{name}"] = max(short, -1.0); rec[f"l{e}_{name}"] = max(long, -1.0)
                rec[f"mae{e}_{name}"] = hi/pe - 1
        rows.append(rec)
    X = pd.DataFrame(rows)
    X["month"] = pd.to_datetime(X.launch, unit="ms").dt.strftime("%Y-%m"); X["wk"] = X.launch // (7*DAY)
    X.to_parquet(OUT_DIR / "launch_day.parquet", index=False)
    res = {}
    def rep(Y, c, lab):
        Y = Y.dropna(subset=[c]); x = Y[c].to_numpy()
        lo, hi = boot(x, Y.wk.to_numpy()); ys = Y.groupby(Y.month.str[:4])[c].mean()
        q = Y.groupby(pd.PeriodIndex(Y.month, freq="Q"))[c].mean()
        print(f"  {lab:<30} n {len(x):>3}  mean {x.mean()*100:+6.2f}% [{lo*100:+6.2f},{hi*100:+6.2f}]  median {np.median(x)*100:+6.2f}%  win {np.mean(x > 0)*100:3.0f}%  "
              f"q+ {(q > 0).sum()}/{len(q)}  " + " ".join(f"{a} {b*100:+.2f}%" for a, b in ys.items()), flush=True)
        return {"n": len(x), "mean": float(x.mean()), "lo": float(lo), "hi": float(hi), "years": ys.to_dict(), "q_pos": int((q > 0).sum()), "q": int(len(q))}
    for per, msk in (("DEV", (X.month >= DEV0) & (X.month < DEV1)), ("PRE", X.month < DEV0), ("OCT-NOV", X.month >= DEV1)):
        Y = X[msk]
        print(f"\n=== {per}: {len(Y)} launches ===")
        for e in ENTRIES:
            for name in EXITS:
                if f"s{e}_{name}" in Y and Y[f"s{e}_{name}"].notna().sum() >= 3:
                    res[f"{per}_s{e}_{name}"] = rep(Y, f"s{e}_{name}", f"short +{e}m -> {name}")
        if f"l15_24h" in Y and Y["l15_24h"].notna().sum() >= 3:
            res[f"{per}_l15_24h"] = rep(Y, "l15_24h", "long +15m -> 24h (reported)")
            m = Y["mae15_24h"].dropna(); print(f"    worst rise within 24 h after +15 m entry: median {m.median()*100:+.1f}%, {np.mean(m >= 0.5)*100:.0f}% saw +50%, {np.mean(m >= 1.0)*100:.0f}% saw +100%")
    p = res["DEV_s15_24h"]
    passed = bool(p["lo"] > 0 and all(v > 0 for v in p["years"].values()) and p["q_pos"] >= 0.6*p["q"])
    print("\nVERDICT (short +15m -> 24h, dev):", "PASS" if passed else "FAIL")
    res["pass"] = passed
    (OUT_DIR / "launch_day.json").write_text(json.dumps(res, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
