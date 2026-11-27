#!/usr/bin/env python3
"""
§4.48 Intraday cross-sectional reversal on liquid Binance perps (hourly). Kill criteria: RESEARCH.md §4.48.

    python research/portfolio/intraday_reversal.py
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))

import json, os

import numpy as np
import pandas as pd

from vss import klines
from vss.config import DATA_DIR, OUT_DIR

HR, DAY = 3_600_000, 86_400_000
COST = 0.0010                    # per side on turnover
DEV0, DEV1 = "2025-03", "2026-10"


def hourly() -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    f = OUT_DIR / "hourly_um.parquet"
    if not f.exists():
        out = []
        syms = sorted(p.split("-1m")[0] for p in os.listdir(DATA_DIR / "klines/um") if p.endswith("-1m.parquet"))
        for n, s in enumerate(syms):
            d = klines.load("um", s)
            if d is None or d.empty:
                continue
            d["h"] = d.ts // HR
            first = d[d.ts % HR == 0][["h", "close"]].rename(columns={"close": "p1"})       # close of minute :00 = entry price
            last = d[d.ts % HR == 59*60_000][["h", "close"]].rename(columns={"close": "c59"})
            qv = d.groupby("h").quote_volume.sum().rename("qv")
            g = first.merge(last, on="h", how="outer").merge(qv, on="h", how="outer"); g["symbol"] = s
            out.append(g)
            if n % 100 == 0:
                print(f"  hourly {n}/{len(syms)}", flush=True)
        pd.concat(out).to_parquet(f, index=False)
    H = pd.read_parquet(f)
    P1 = H.pivot(index="h", columns="symbol", values="p1").sort_index()
    C59 = H.pivot(index="h", columns="symbol", values="c59").reindex(P1.index)
    QV = H.pivot(index="h", columns="symbol", values="qv").reindex(P1.index)
    full = pd.RangeIndex(P1.index.min(), P1.index.max() + 1)
    return P1.reindex(full), C59.reindex(full), QV.reindex(full)


def run(P1, C59, QV, F, Hh, resid=False):
    # signal at the start of hour h uses closes through minute :59 of hour h-1
    sig = C59.shift(1)/C59.shift(1 + F) - 1
    if resid:
        r1 = np.log(C59/C59.shift(1)); b = r1["BTCUSDT"]
        beta = (r1.rolling(168, min_periods=120).cov(b)).div(b.rolling(168, min_periods=120).var(), axis=0).shift(1)
        sig = sig - beta*(sig["BTCUSDT"].values[:, None])
    age = P1.notna().cumsum()
    elig = (age >= 720) & (QV.shift(1).rolling(24, min_periods=20).sum() >= 2e7) & sig.notna() & P1.notna()
    fwd = P1.shift(-1)/P1 - 1                                   # hour h entry (minute :00) -> hour h+1
    S = sig.where(elig)
    rk = S.rank(axis=1, pct=True); n = elig.sum(axis=1)
    lo = (rk <= 0.10) & (n >= 20).values[:, None]; hi = (rk > 0.90) & (n >= 20).values[:, None]
    w = lo.astype(float).div(lo.sum(axis=1).replace(0, np.nan), axis=0).fillna(0) - hi.astype(float).div(hi.sum(axis=1).replace(0, np.nan), axis=0).fillna(0)
    W = w.rolling(Hh, min_periods=1).mean() if Hh > 1 else w
    gross = (W*fwd.fillna(0)).sum(axis=1)
    turn = (W - W.shift(1)).abs().sum(axis=1)
    net = gross - COST*turn
    D = pd.DataFrame({"gross": gross, "net": net, "turn": turn})
    D["day"] = D.index // 24
    Dd = D.groupby("day").agg(gross=("gross", "sum"), net=("net", "sum"), turn=("turn", "sum"))
    Dd["month"] = pd.to_datetime(Dd.index*DAY, unit="ms").strftime("%Y-%m")
    return Dd[Dd.turn > 0]


def stats(B, col, lab):
    x = B[col].to_numpy(); wk = B.index.to_numpy() // 7
    rng = np.random.default_rng(0); u = np.unique(wk); idx = {k: np.flatnonzero(wk == k) for k in u}
    bs = [np.concatenate([idx[k] for k in rng.choice(u, len(u))]) for _ in range(1000)]
    lo, hi = np.percentile([x[b].mean() for b in bs], [2.5, 97.5])
    sh = x.mean()/x.std()*np.sqrt(365) if x.std() > 0 else np.nan
    yrs = B.groupby(B.month.str[:4])[col].mean(); m = B.groupby("month")[col].sum()
    mo = sorted(B.month.unique()); out = {}
    for k in (1, 2, 3):
        eqs = [100*np.prod(np.maximum(1 + k*B[B.month.isin(mo[i:i+2])][col].to_numpy(), 0)) for i in range(len(mo) - 1)]
        out[f"{k}x"] = float(np.median(eqs))
    print(f"  {lab:<34} days {len(x)}  mean/day {x.mean()*100:+.3f}% [{lo*100:+.3f},{hi*100:+.3f}]  Sharpe {sh:+.2f}  months+ {(m > 0).sum()}/{len(m)}  "
          + " ".join(f"{a} {b*100:+.3f}%" for a, b in yrs.items()) + f"  | $100->2mo median 1x ${out['1x']:.0f} 3x ${out['3x']:.0f}", flush=True)
    return {"mean": float(x.mean()), "lo": float(lo), "hi": float(hi), "sharpe": float(sh), "years": yrs.to_dict(), "money": out}


def main() -> int:
    P1, C59, QV = hourly()
    print(f"hourly panel {P1.shape}", flush=True)
    res = {}
    for F, Hh, resid in ((1, 4, False), (1, 1, False), (1, 12, False), (4, 4, False), (4, 12, False), (1, 4, True)):
        B = run(P1, C59, QV, F, Hh, resid)
        lab = f"F{F}_H{Hh}{'_resid' if resid else ''}"
        print(f"\n=== {lab}: avg daily turnover {B.turn.mean():.1f}x ===")
        for name, msk in (("DEV", (B.month >= DEV0) & (B.month < DEV1)), ("PRE", B.month < DEV0), ("OCT-NOV", B.month >= DEV1)):
            if msk.sum() < 10:
                continue
            res[f"{lab}_{name}_net"] = stats(B[msk], "net", f"{name} net")
            res[f"{lab}_{name}_gross"] = stats(B[msk], "gross", f"{name} gross (before costs)")
    p = res["F1_H4_DEV_net"]
    passed = bool(p["lo"] > 0 and p["sharpe"] >= 1.5 and all(v > 0 for v in p["years"].values()))
    print("\nVERDICT (F=1, H=4, dev):", "PASS" if passed else "FAIL")
    res["pass"] = passed
    (OUT_DIR / "intraday_reversal.json").write_text(json.dumps(res, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
