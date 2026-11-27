#!/usr/bin/env python3
"""
§4.33 Market-neutral cross-sectional long/short book on Binance USDT perps (daily, 00:00 UTC).
Kill criteria: RESEARCH.md §4.33.

    python research/portfolio/xsection.py
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))

import json
import os

import numpy as np
import pandas as pd
from scipy.stats import spearmanr
from sklearn.ensemble import HistGradientBoostingRegressor

from live.model import PARAMS
from vss import klines
from vss.config import DATA_DIR, OUT_DIR

DAY = 86_400_000
COST = 0.0005
SIG = ["r1", "r3", "r7", "r30", "dd30", "rv30", "vshock", "tb", "rng", "lqv", "spk_pool", "spk_all"]
DEV0, DEV1 = "2025-03", "2026-10"


def daily_bars() -> pd.DataFrame:
    f = OUT_DIR / "daily_bars_um.parquet"
    if f.exists():
        return pd.read_parquet(f)
    out = []
    syms = sorted(p.split("-1m")[0] for p in os.listdir(DATA_DIR / "klines" / "um") if p.endswith("-1m.parquet"))
    for n, s in enumerate(syms):
        d = klines.load("um", s)
        if d.empty:
            continue
        d["day"] = d.ts // DAY
        g = d.groupby("day").agg(open=("open", "first"), high=("high", "max"), low=("low", "min"), close=("close", "last"),
                                 qv=("quote_volume", "sum"), tbq=("taker_buy_quote", "sum"), bars=("ts", "size"))
        g["symbol"] = s
        out.append(g.reset_index())
        if n % 100 == 0:
            print(f"  daily bars {n}/{len(syms)}", flush=True)
    D = pd.concat(out, ignore_index=True)
    D.to_parquet(f, index=False)
    return D


def funding_daily() -> pd.DataFrame:
    out = []
    for p in os.listdir(DATA_DIR / "funding" / "um"):
        x = pd.read_parquet(DATA_DIR / "funding" / "um" / p, columns=["ts", "rate"])
        x["symbol"] = p.split("-")[0].replace(".parquet", "")
        out.append(x)
    F = pd.concat(out); F["day"] = F.ts // DAY
    return F.groupby(["symbol", "day"]).rate.sum().rename("fund").reset_index()


def panel() -> pd.DataFrame:
    D = daily_bars().sort_values(["symbol", "day"]).reset_index(drop=True)
    D = D[D.bars >= 1380].copy()
    g = D.groupby("symbol")
    full = (D.day - g.day.shift(1)) == 1                   # consecutive day
    c = D.close
    D["r1"] = np.where(full, c/g.close.shift(1) - 1, np.nan)
    for k in (3, 7, 30):
        D[f"r{k}"] = np.where((D.day - g.day.shift(k)) == k, c/g.close.shift(k) - 1, np.nan)
    D["dd30"] = c/g.high.transform(lambda x: x.rolling(30, min_periods=20).max()) - 1
    lr = np.log(c/g.close.shift(1)).where(full)
    D["rv30"] = lr.groupby(D.symbol).transform(lambda x: x.rolling(30, min_periods=20).std())
    q20 = g.qv.transform(lambda x: x.shift(1).rolling(20, min_periods=15).median())
    D["vshock"] = np.log((D.qv + 1)/(q20 + 1)); D["lqv"] = np.log(q20 + 1)
    D["tb"] = D.tbq/D.qv.replace(0, np.nan)
    D["rng"] = (D.high - D.low)/g.close.shift(1)
    D["age"] = g.cumcount()
    nxt_ok = (g.day.shift(-1) - D.day) == 1
    D["y1"] = np.where(nxt_ok, g.close.shift(-1)/c - 1, np.nan)
    ok3 = (g.day.shift(-3) - D.day) == 3
    D["y3"] = np.where(ok3, g.close.shift(-3)/c - 1, np.nan)
    D["q20"] = q20
    S = pd.read_parquet(OUT_DIR / "direction_rows.parquet", columns=["symbol", "ts", "pct_m"])
    S["day"] = S.ts // DAY
    sp = S.groupby(["symbol", "day"]).agg(spk_all=("ts", "size"), spk_pool=("pct_m", lambda x: int((x >= 0.85).sum()))).reset_index()
    D = D.merge(sp, on=["symbol", "day"], how="left").fillna({"spk_all": 0, "spk_pool": 0})
    D = D.merge(funding_daily(), on=["symbol", "day"], how="left")
    D["fund_next"] = D.groupby("symbol").fund.shift(-1)
    D["month"] = pd.to_datetime(D.day*DAY, unit="ms").dt.strftime("%Y-%m")
    U = D[(D.age >= 30) & (D.q20 >= 5e6) & D.y1.notna()].copy()
    for s in SIG:
        U[f"k_{s}"] = U.groupby("day")[s].rank(pct=True)
    U["k_y1"] = U.groupby("day").y1.rank(pct=True); U["k_y3"] = U.groupby("day").y3.rank(pct=True)
    return U


def book(U: pd.DataFrame, score: str, tgt: str = "y1", step: int = 1, q: float = 0.2) -> pd.DataFrame:
    rows, prev = [], {}
    days = sorted(U.day.unique())[::step]
    for d in days:
        x = U[(U.day == d) & U[score].notna()]
        if len(x) < 20:
            continue
        n = max(1, int(len(x)*q))
        x = x.sort_values(score)
        lo, hi = x.head(n), x.tail(n)
        w = {**{s: 1/n for s in hi.symbol}, **{s: -1/n for s in lo.symbol}}
        turn = sum(abs(w.get(s, 0) - prev.get(s, 0)) for s in set(w) | set(prev))
        gross = hi[tgt].mean() - lo[tgt].mean()
        fund = -(hi.fund_next.mean() if hi.fund_next.notna().any() else 0) + (lo.fund_next.mean() if lo.fund_next.notna().any() else 0)
        rows.append({"day": d, "gross": gross, "cost": COST*turn, "fund": fund if step == 1 else 0.0, "n": len(x)})
        prev = w
    B = pd.DataFrame(rows)
    B["net"] = B.gross - B.cost
    B["net_f"] = B.net + B.fund.fillna(0)
    B["month"] = pd.to_datetime(B.day*DAY, unit="ms").dt.strftime("%Y-%m")
    return B


def stats(B: pd.DataFrame, col: str, label: str, per_year: float = 365) -> dict:
    x = B[col].to_numpy(); wk = (B.day.to_numpy() // 7)
    rng = np.random.default_rng(0); w = np.unique(wk); idx = {k: np.flatnonzero(wk == k) for k in w}
    bs = [np.concatenate([x[idx[k]] for k in rng.choice(w, len(w))]).mean() for _ in range(2000)]
    lo, hi = np.percentile(bs, [2.5, 97.5])
    sh = x.mean()/x.std()*np.sqrt(per_year) if x.std() > 0 else np.nan
    yrs = B.groupby(B.month.str[:4])[col].mean()
    m = B.groupby("month")[col].sum()
    out = {}
    for k in (1, 2, 3):
        eqs = []
        mo = sorted(B.month.unique())
        for i in range(len(mo) - 1):
            r = B[B.month.isin(mo[i:i+2])][col].to_numpy()
            eqs.append(100*np.prod(np.maximum(1 + k*r, 0)))
        out[f"{k}x"] = {"median": float(np.median(eqs)), "ge1100": float(np.mean(np.array(eqs) >= 1100))}
    print(f"  {label:<36} days {len(B):>4}  mean/day {x.mean()*100:+.3f}% [{lo*100:+.3f},{hi*100:+.3f}]  Sharpe {sh:+.2f}  "
          f"months+ {(m > 0).sum()}/{len(m)}  " + " ".join(f"{a} {b*100:+.3f}%" for a, b in yrs.items())
          + f"  | $100->2mo median 1x ${out['1x']['median']:.0f} 2x ${out['2x']['median']:.0f} 3x ${out['3x']['median']:.0f}", flush=True)
    return {"mean": float(x.mean()), "lo": float(lo), "hi": float(hi), "sharpe": float(sh), "years": yrs.to_dict(),
            "months_pos": int((m > 0).sum()), "months": int(len(m)), "money": out}


def main() -> int:
    U = panel()
    print(f"panel: {len(U):,} coin-days, {U.symbol.nunique()} symbols, median {U.groupby('day').size().median():.0f} coins/day, "
          f"{pd.to_datetime(U.day.min()*DAY, unit='ms').date()} -> {pd.to_datetime(U.day.max()*DAY, unit='ms').date()}", flush=True)
    months = sorted(U.month.unique()); test = [m for m in months if m >= DEV0]
    kcols = [f"k_{s}" for s in SIG]
    U["pred"] = np.nan; U["pred3"] = np.nan
    for s in SIG:
        U[f"sg_{s}"] = np.nan
    for M in test:
        m0 = int(pd.Timestamp(M + "-01").timestamp()*1000)//DAY
        tr = U.day <= m0 - 2; te = U.month == M
        U.loc[te, "pred"] = HistGradientBoostingRegressor(**PARAMS).fit(U.loc[tr, kcols], U.loc[tr, "k_y1"]).predict(U.loc[te, kcols])
        tr3 = (U.day <= m0 - 4) & U.k_y3.notna()
        U.loc[te, "pred3"] = HistGradientBoostingRegressor(**PARAMS).fit(U.loc[tr3, kcols], U.loc[tr3, "k_y3"]).predict(U.loc[te, kcols])
        T = U[tr & U[kcols[0]].notna()]
        for s in SIG:
            ic = T.groupby("day").apply(lambda g: spearmanr(g[f"k_{s}"], g.k_y1).correlation if g[f"k_{s}"].nunique() > 2 else np.nan).mean()
            U.loc[te, f"sg_{s}"] = np.sign(ic)*U.loc[te, f"k_{s}"]
        print(f"  {M} trained", flush=True)
    V = U[U.month >= DEV0]
    res = {}
    for lab, msk in (("DEV 2025-03 -> 2026-09", V.month < DEV1), ("Oct-Nov 2026 (reported)", V.month >= DEV1)):
        W = V[msk]
        print(f"\n=== {lab} ===")
        Bc = book(W, "pred")
        res[lab] = {"combined": stats(Bc, "net", "COMBINED (primary), net of costs"),
                    "combined_gross": stats(Bc, "gross", "combined, before costs"),
                    "combined_fund": stats(Bc[Bc.fund.abs() > 0], "net_f", "combined, net incl. funding (2026)")}
        B3 = book(W, "pred3", "y3", step=3)
        res[lab]["hold3"] = stats(B3, "net", "3-day hold (secondary)", per_year=365/3)
        for s in SIG:
            res[lab][s] = stats(book(W, f"sg_{s}"), "net", f"single: {s}")
        print(f"  avg turnover cost/day {Bc.cost.mean()*100:.3f}%")
    p = res["DEV 2025-03 -> 2026-09"]["combined"]
    passed = bool(p["lo"] > 0 and p["sharpe"] >= 1.0 and all(v > 0 for v in p["years"].values()))
    print("\nVERDICT (combined, dev):", "PASS" if passed else "FAIL")
    res["pass"] = passed
    (OUT_DIR / "xsection.json").write_text(json.dumps(res, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
