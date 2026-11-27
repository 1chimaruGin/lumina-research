#!/usr/bin/env python3
"""
§4.37 Cross-venue funding carry, Binance vs Hyperliquid. Daily at 00:00 UTC: s = Binance - Hyperliquid funding summed
over the past day; enter when the 3-day mean |s| >= theta on the side that collects s, exit below theta/2 or on a sign
flip; up to 10 coins, 1/10 of capital each, both legs at 1x margin. Kill criteria: RESEARCH.md §4.37.

    python research/carry/xvenue_carry.py
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))

import json

import numpy as np
import pandas as pd

from vss.config import OUT_DIR

DAY = 86_400_000
COST = 0.0005 + 0.00045          # taker per side, both legs, per unit notional
DEV0, DEV1 = "2025-03", "2026-10"
SLOTS = 10


def panel() -> pd.DataFrame:
    fb = pd.read_parquet(OUT_DIR / "funding_bin.parquet"); fh = pd.read_parquet(OUT_DIR / "funding_hl.parquet")
    fb["day"] = fb.ts // DAY; fh["day"] = fh.ts // DAY
    B = fb.groupby(["symbol", "day"]).rate.sum().rename("fb"); Hh = fh.groupby(["symbol", "day"]).rate.agg(["sum", "size"])
    Hh = Hh[Hh["size"] >= 20]["sum"].rename("fh")           # need most of the day's hourly prints
    P = pd.concat([B, Hh], axis=1, join="inner").reset_index()
    db = pd.read_parquet(OUT_DIR / "daily_bars_um.parquet")[["symbol", "day", "close", "high", "low"]]
    hk = pd.read_parquet(OUT_DIR / "hl_daily.parquet"); hk["day"] = hk.ts // DAY
    P = P.merge(db, on=["symbol", "day"]).merge(hk[["symbol", "day", "close"]].rename(columns={"close": "hclose"}), on=["symbol", "day"])
    P = P.sort_values(["symbol", "day"]).reset_index(drop=True)
    g = P.groupby("symbol")
    P["s"] = P.fb - P.fh
    P["m3"] = g.s.transform(lambda x: x.rolling(3, min_periods=3).mean())
    cons = (g.day.shift(-1) - P.day) == 1
    # next day's realised carry and basis for a position opened at this day's close
    P["s_next"] = np.where(cons, g.s.shift(-1), np.nan)
    P["rb"] = np.where(cons, g.close.shift(-1)/P.close - 1, np.nan)
    P["rh"] = np.where(cons, g.hclose.shift(-1)/P.hclose - 1, np.nan)
    P["up_next"] = np.where(cons, g.high.shift(-1)/P.close - 1, np.nan); P["dn_next"] = np.where(cons, 1 - g.low.shift(-1)/P.close, np.nan)
    P["month"] = pd.to_datetime(P.day*DAY, unit="ms").dt.strftime("%Y-%m")
    return P


def run(P: pd.DataFrame, theta: float, lev: float = 1.0, extra_slip: float = 0.0) -> pd.DataFrame:
    held: dict[str, int] = {}
    out = []
    for d, x in P.groupby("day"):
        x = x.set_index("symbol")
        for s in list(held):                                   # exits
            if s not in x.index or not np.isfinite(x.m3[s]) or abs(x.m3[s]) < theta/2 or np.sign(x.m3[s]) != held[s]:
                del held[s]
        cand = x[(x.m3.abs() >= theta) & ~x.index.isin(list(held))].sort_values("m3", key=np.abs, ascending=False)
        new = list(cand.index[:max(0, SLOTS - len(held))])
        for s in new:
            held[s] = int(np.sign(x.m3[s]))
        r = 0.0; cost_day = 0.0
        for s, side in held.items():
            if not np.isfinite(x.s_next.get(s, np.nan)) or not np.isfinite(x.rh.get(s, np.nan)):
                continue
            pnl = side*x.s_next[s] + side*(x.rh[s] - x.rb[s])
            c = 2*(COST + extra_slip)*(1 if s in new else 0)   # entry + exit charged up front
            # one leg is short on the venue that pays, the other long; liquidate a slot if the Binance range breaches 1/lev
            adverse = x.up_next[s] if side > 0 else x.dn_next[s]
            if lev > 1 and adverse >= 1/lev - 0.005:
                pnl = -1/lev
            r += (lev*pnl - lev*c)/2/SLOTS                       # capital = both legs' margin
            cost_day += lev*c/2/SLOTS
        out.append({"day": d, "ret": r, "n": len(held), "cost": cost_day})
    B = pd.DataFrame(out)
    B["month"] = pd.to_datetime(B.day*DAY, unit="ms").dt.strftime("%Y-%m")
    return B


def stats(B, lab):
    x = B.ret.to_numpy(); wk = B.day.to_numpy() // 7
    rng = np.random.default_rng(0); u = np.unique(wk); idx = {k: np.flatnonzero(wk == k) for k in u}
    bs = [np.concatenate([idx[k] for k in rng.choice(u, len(u))]) for _ in range(2000)]
    lo, hi = np.percentile([x[b].mean() for b in bs], [2.5, 97.5])
    sh = x.mean()/x.std()*np.sqrt(365) if x.std() > 0 else np.nan
    yrs = B.groupby(B.month.str[:4]).ret.mean(); m = B.groupby("month").ret.sum()
    mo = sorted(B.month.unique()); eqs = [100*np.prod(1 + B[B.month.isin(mo[i:i+2])].ret.to_numpy()) for i in range(len(mo) - 1)]
    print(f"  {lab:<40} days {len(x)}  mean/day {x.mean()*100:+.4f}% [{lo*100:+.4f},{hi*100:+.4f}]  APR {((1 + x.mean())**365 - 1)*100:+.1f}%  Sharpe {sh:+.2f}  "
          f"months+ {(m > 0).sum()}/{len(m)}  avg coins held {B.n.mean():.1f}  " + " ".join(f"{a} {b*100:+.4f}%" for a, b in yrs.items())
          + f"  | $100->2mo median ${np.median(eqs):.0f}", flush=True)
    return {"mean": float(x.mean()), "lo": float(lo), "hi": float(hi), "sharpe": float(sh), "years": yrs.to_dict(),
            "m_pos": int((m > 0).sum()), "m": int(len(m)), "median_2mo": float(np.median(eqs)), "ge1100": float(np.mean(np.array(eqs) >= 1100))}


def main() -> int:
    P = panel()
    print(f"panel: {len(P):,} coin-days, {P.symbol.nunique()} coins on both venues; median |s| {P.s.abs().median()*100:.4f}%/day, "
          f"p90 {P.s.abs().quantile(0.9)*100:.4f}%, p99 {P.s.abs().quantile(0.99)*100:.4f}%", flush=True)
    res = {}
    for theta in (0.0003, 0.0005, 0.0010):
        print(f"\n=== theta {theta*100:.2f}%/day ===")
        for lev in (1, 2, 3):
            B = run(P, theta, lev)
            for lab, msk in (("DEV", (B.month >= DEV0) & (B.month < DEV1)), ("OCT 2026", B.month >= DEV1)):
                if msk.any():
                    res[f"th{theta}_x{lev}_{lab}"] = stats(B[msk], f"{lab} {lev}x")
        B = run(P, theta, 1, extra_slip=0.001)
        res[f"th{theta}_slip_DEV"] = stats(B[(B.month >= DEV0) & (B.month < DEV1)], "DEV 1x, +0.10% slippage per entry")
        if theta == 0.0005:
            B = run(P, theta, 1); D = B[(B.month >= DEV0) & (B.month < DEV1)]
            print(f"    (1x dev) funding-only vs basis split is in the per-coin rows; entry cost/day {D.cost.mean()*100:.4f}%")
    p = res["th0.0005_x1_DEV"]
    passed = bool(p["lo"] > 0 and p["sharpe"] >= 2 and all(v > 0 for v in p["years"].values()))
    print("\nVERDICT (theta 0.05%/day, 1x, dev):", "PASS" if passed else "FAIL")
    res["pass"] = passed
    (OUT_DIR / "xvenue_carry.json").write_text(json.dumps(res, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
