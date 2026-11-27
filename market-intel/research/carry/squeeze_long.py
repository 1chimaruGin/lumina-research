#!/usr/bin/env python3
"""§4.60 Long coins whose 3-day funding <= -0.30% (crowded shorts), hold 7 d, stop -20%. Kill criteria: RESEARCH.md §4.60."""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1] / "listing"))
import json
import numpy as np
import pandas as pd
from listing_bleed import boot
from vss.config import OUT_DIR

DAY = 86_400_000
COST, SLIP = 0.0010, 0.0030
DEV0, DEV1 = "2025-03", "2026-10"


def trades(D, FD, thr, hold, stop=0.20):
    rows = []
    for s, g in D.groupby("symbol"):
        g = g.sort_values("day").set_index("day")
        if s not in FD.columns:
            continue
        f = FD[s].reindex(g.index).fillna(0.0)
        f3 = f.rolling(3, min_periods=3).sum()
        liq = g.qv.rolling(20, min_periods=15).median(); age = np.arange(len(g))
        last = -10**9
        idx = g.index.to_numpy()
        for k, d in enumerate(idx):
            if age[k] < 30 or not (f3.iloc[k] <= -thr) or liq.iloc[k] < 5e6 or d - last < 7:
                continue
            if k + hold >= len(idx) or idx[k + hold] - d != hold:
                continue
            pe = g.close.iloc[k]; ret = None; fund = 0.0
            for j in range(1, hold + 1):
                fund += f.iloc[k + j]
                if g.low.iloc[k + j] <= pe*(1 - stop):
                    ret = -stop - SLIP; break
            if ret is None:
                ret = g.close.iloc[k + hold]/pe - 1
            rows.append({"symbol": s, "day": d, "ret": ret - fund - 2*COST, "fund": fund, "f3": f3.iloc[k],
                         "month": pd.to_datetime(d*DAY, unit="ms").strftime("%Y-%m")})
            last = d
    return pd.DataFrame(rows)


def money(T, lev, months, hold):
    out = []
    for i in range(len(months) - 1):
        W = T[T.month.isin(months[i:i+2])].sort_values("day"); eq, op = 100.0, []
        for r in W.itertuples():
            done = [p for p in op if p[0] <= r.day]; op = [p for p in op if p[0] > r.day]
            for _, m, x in done:
                eq += m*lev*max(x, -1/lev)
            op.append((r.day + hold, 0.10*eq, r.ret))
        for _, m, x in op:
            eq += m*lev*max(x, -1/lev)
        out.append(eq)
    a = np.array(out); return float(np.median(a)), float(np.mean(a >= 1100)), float(a.min()), float(a.max())


def main() -> int:
    D = pd.read_parquet(OUT_DIR / "daily_bars_um.parquet"); D = D[D.bars >= 1380]
    F = pd.read_parquet(OUT_DIR / "funding_bin.parquet"); F["day"] = F.ts // DAY
    FD = F.groupby(["day", "symbol"]).rate.sum().unstack()
    res = {}
    for thr in (0.0030, 0.0015, 0.0060):
        for hold in (7, 3):
            T = trades(D, FD, thr, hold)
            T["wk"] = T.day // 7
            print(f"\n=== 3-day funding <= -{thr*100:.2f}%, hold {hold} d: {len(T)} trades ===")
            for per, msk in (("DEV", (T.month >= DEV0) & (T.month < DEV1)), ("PRE", T.month < DEV0), ("OCT", T.month >= DEV1)):
                Y = T[msk]
                if len(Y) < 5:
                    continue
                x = Y.ret.to_numpy(); lo, hi = boot(x, Y.wk.to_numpy()); ys = Y.groupby(Y.month.str[:4]).ret.mean()
                mm = money(Y, 1, sorted(Y.month.unique()), hold) if per == "DEV" else None
                res[f"t{thr}_h{hold}_{per}"] = {"n": len(x), "mean": float(x.mean()), "lo": float(lo), "hi": float(hi), "years": ys.to_dict(), "money1x": mm}
                print(f"  {per:<4} n {len(x):>4}  mean {x.mean()*100:+.2f}% [{lo*100:+.2f},{hi*100:+.2f}]  median {np.median(x)*100:+.2f}%  win {np.mean(x > 0)*100:.0f}%  "
                      f"best {x.max()*100:+.0f}%  funding paid {Y.fund.mean()*100:+.2f}%  " + " ".join(f"{a} {b*100:+.2f}%" for a, b in ys.items())
                      + (f"  | $100->2mo 1x median ${mm[0]:.0f} (>= $1,100 {mm[1]*100:.0f}%, worst ${mm[2]:.0f}, best ${mm[3]:.0f})" if mm else ""), flush=True)
    p = res["t0.003_h7_DEV"]
    passed = bool(p["lo"] > 0 and all(v > 0 for v in p["years"].values()))
    print("\nVERDICT (-0.30%, 7 d, dev):", "PASS" if passed else "FAIL")
    res["pass"] = passed
    (OUT_DIR / "squeeze_long.json").write_text(json.dumps(res, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
