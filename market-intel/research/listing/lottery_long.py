#!/usr/bin/env python3
"""§4.57 Lottery long on new perps: long launch + 15 min, stop -10%, trail 25% once +20%, 72 h max. Kill criteria: RESEARCH.md §4.57."""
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
FEE, SLIP = 0.0008, 0.0030
DEV0, DEV1 = "2025-03", "2026-10"
VARIANTS = [(sl, tr) for sl in (0.05, 0.10, 0.15) for tr in (0.15, 0.25, 0.40)]


def sim(o, h, l, ie, n, sl, tr, arm=0.20):
    pe = o[ie]; stop = pe*(1 - sl); peak = pe
    for j in range(ie, min(ie + n, len(o))):
        if l[j] <= stop:
            return stop*(1 - SLIP)/pe - 1 - FEE, j
        peak = max(peak, h[j])
        if peak >= pe*(1 + arm):
            stop = max(stop, peak*(1 - tr))
    j = min(ie + n, len(o) - 1)
    return o[j]/pe - 1 - FEE, j


def money(T, lev, months):
    finals = []
    for i in range(len(months) - 1):
        W = T[T.month.isin(months[i:i+2])].sort_values("t_in")
        eq, open_ = 100.0, []
        for r in W.itertuples():
            done = [p for p in open_ if p[0] <= r.t_in]; open_ = [p for p in open_ if p[0] > r.t_in]
            for _, m, ret in done:
                eq += m*lev*max(ret, -1/lev)
            m = 0.10*eq; open_.append((r.t_out, m, r.ret))
        for _, m, ret in open_:
            eq += m*lev*max(ret, -1/lev)
        finals.append(eq)
    f = np.array(finals)
    return {"median": float(np.median(f)), "ge1100": float(np.mean(f >= 1100)), "min": float(f.min()), "max": float(f.max())}


def main() -> int:
    D = pd.read_parquet(OUT_DIR / "daily_bars_um.parquet")
    first = D.groupby("symbol").day.min(); syms = first[first >= FIRST].index.tolist()
    Fb = pd.read_parquet(OUT_DIR / "funding_bin.parquet"); F = {s: g for s, g in Fb.groupby("symbol")}
    rows = []
    for s in syms:
        d = klines.load("um", s)
        if d is None or len(d) < 4500:
            continue
        t = d.ts.to_numpy(); o = d.open.to_numpy(float); h = d.high.to_numpy(float); l = d.low.to_numpy(float)
        ie = np.searchsorted(t, t[0] + 15*MIN)
        rec = {"symbol": s, "t_in": int(t[ie])}
        for sl, tr in VARIANTS:
            r, j = sim(o, h, l, ie, 4320, sl, tr)
            f = F.get(s); fund = 0.0 if f is None else f[(f.ts > t[ie]) & (f.ts <= t[j])].rate.sum()
            rec[f"r_{sl}_{tr}"] = r - fund; rec[f"out_{sl}_{tr}"] = int(t[j])
        rows.append(rec)
    X = pd.DataFrame(rows)
    X["month"] = pd.to_datetime(X.t_in, unit="ms").dt.strftime("%Y-%m"); X["wk"] = X.t_in // (7*DAY)
    X.to_parquet(OUT_DIR / "lottery_long.parquet", index=False)
    res = {}
    for per, msk in (("DEV", (X.month >= DEV0) & (X.month < DEV1)), ("PRE", X.month < DEV0)):
        Y = X[msk]; months = sorted(Y.month.unique())
        print(f"\n=== {per}: {len(Y)} launches ===")
        for sl, tr in VARIANTS:
            c = f"r_{sl}_{tr}"; x = Y[c].to_numpy(); lo, hi = boot(x, Y.wk.to_numpy()); ys = Y.groupby(Y.month.str[:4])[c].mean()
            T = Y.assign(ret=Y[c], t_out=Y[f"out_{sl}_{tr}"])
            mm = {lev: money(T, lev, months) for lev in (1, 3)} if per == "DEV" else {}
            res[f"{per}_{sl}_{tr}"] = {"n": len(x), "mean": float(x.mean()), "lo": float(lo), "hi": float(hi), "years": ys.to_dict(), "money": mm}
            tag = "  <- primary" if (sl, tr) == (0.10, 0.25) else ""
            mtxt = "  | $100->2mo " + "  ".join(f"{lev}x median ${v['median']:.0f} (>= $1,100 {v['ge1100']*100:.0f}%, worst ${v['min']:.0f}, best ${v['max']:.0f})" for lev, v in mm.items()) if mm else ""
            print(f"  stop {sl*100:.0f}% trail {tr*100:.0f}%: mean {x.mean()*100:+.2f}% [{lo*100:+.2f},{hi*100:+.2f}]  median {np.median(x)*100:+.2f}%  win {np.mean(x > 0)*100:.0f}%  "
                  f"best {x.max()*100:+.0f}%  " + " ".join(f"{a} {b*100:+.2f}%" for a, b in ys.items()) + mtxt + tag, flush=True)
    p = res["DEV_0.1_0.25"]; q = res["PRE_0.1_0.25"]
    passed = bool(p["lo"] > 0 and all(v > 0 for v in p["years"].values()) and q["mean"] > 0)
    print("\nVERDICT (stop 10%, trail 25%, dev + pre):", "PASS (-> forward paper test)" if passed else "FAIL")
    res["pass"] = passed
    (OUT_DIR / "lottery_long.json").write_text(json.dumps(res, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
