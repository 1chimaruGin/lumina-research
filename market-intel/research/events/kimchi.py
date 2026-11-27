#!/usr/bin/env python3
"""§4.52 Kimchi premium (Upbit KRW vs Binance) as a cross-sectional daily signal. Kill criteria: RESEARCH.md §4.52."""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1] / "portfolio"))
import json, os, time, urllib.request
import numpy as np
import pandas as pd
from scipy.stats import spearmanr
from vss.config import DATA_DIR, OUT_DIR

DAY = 86_400_000
COST = 0.0010
DEV0, DEV1 = "2025-03", "2026-10"
UA = {"User-Agent": "research-client"}


def get(u):
    for a in range(6):
        try:
            return json.loads(urllib.request.urlopen(urllib.request.Request(u, headers=UA), timeout=20).read())
        except Exception:
            time.sleep(3*(a + 1))
    return []


def upbit_daily() -> pd.DataFrame:
    f = OUT_DIR / "upbit_daily.parquet"
    if f.exists():
        return pd.read_parquet(f)
    perps = {p.split("-1m")[0] for p in os.listdir(DATA_DIR / "klines/um") if p.endswith("-1m.parquet")}
    mk = [m["market"] for m in get("https://api.upbit.com/v1/market/all") if m["market"].startswith("KRW-")]
    mk = [m for m in mk if m == "KRW-USDT" or f"{m[4:]}USDT" in perps or f"1000{m[4:]}USDT" in perps]
    print(f"{len(mk)} KRW markets to fetch", flush=True)
    out = []
    for n, m in enumerate(mk):
        to = None
        for _ in range(5):                                   # 5 x 200 days
            u = f"https://api.upbit.com/v1/candles/days?market={m}&count=200" + (f"&to={to}" if to else "")
            x = get(u); time.sleep(0.25)
            if not x:
                break
            out += [(m, r["candle_date_time_utc"], r["trade_price"]) for r in x]
            to = x[-1]["candle_date_time_utc"].replace("T", "%20")
            if x[-1]["candle_date_time_utc"] < "2024-08-01":
                break
        if n % 25 == 0:
            print(f"  {n}/{len(mk)}", flush=True)
    U = pd.DataFrame(out, columns=["market", "date", "krw"]).drop_duplicates(["market", "date"])
    U["day"] = pd.to_datetime(U.date).astype("int64") // 10**6 // DAY
    U.to_parquet(f, index=False)
    return U


def main() -> int:
    U = upbit_daily()
    fx = U[U.market == "KRW-USDT"].set_index("day").krw
    D = pd.read_parquet(OUT_DIR / "daily_bars_um.parquet")
    U = U[U.market != "KRW-USDT"].copy(); U["tk"] = U.market.str[4:]
    rows = []
    syms = set(D.symbol)
    U["symbol"] = [f"{t}USDT" if f"{t}USDT" in syms else f"1000{t}USDT" for t in U.tk]
    U["mult"] = [1.0 if f"{t}USDT" in syms else 1000.0 for t in U.tk]
    M = U.merge(D[["symbol", "day", "close", "qv", "bars"]], on=["symbol", "day"])
    M["fx"] = M.day.map(fx)
    M = M[(M.bars >= 1380) & M.fx.notna()].sort_values(["symbol", "day"])
    M["prem"] = M.krw*M.mult/(M.close*M.fx) - 1
    g = M.groupby("symbol")
    cons = (M.day - g.day.shift(1)) == 1
    M["dprem"] = np.where(cons, M.prem - g.prem.shift(1), np.nan)
    M["y1"] = np.where((g.day.shift(-1) - M.day) == 1, g.close.shift(-1)/M.close - 1, np.nan)
    M["y3"] = np.where((g.day.shift(-3) - M.day) == 3, g.close.shift(-3)/M.close - 1, np.nan)
    M["q20"] = g.qv.transform(lambda x: x.shift(1).rolling(20, min_periods=15).median())
    M["month"] = pd.to_datetime(M.day*DAY, unit="ms").dt.strftime("%Y-%m")
    M = M[(M.q20 >= 5e6) & M.y1.notna() & (M.prem.abs() < 0.5)]
    print(f"panel {len(M):,} coin-days, {M.symbol.nunique()} coins, median {M.groupby('day').size().median():.0f}/day; premium median {M.prem.median()*100:+.2f}%, p95 {M.prem.quantile(.95)*100:+.2f}%", flush=True)
    M.to_parquet(OUT_DIR / "kimchi_panel.parquet", index=False)
    res = {}
    for sig in ("dprem", "prem"):
        ic = M.dropna(subset=[sig]).groupby("day").apply(lambda x: spearmanr(x[sig], x.y1).correlation if len(x) >= 10 else np.nan)
        sgn = np.sign(ic.shift(1).rolling(60, min_periods=40).mean())
        prev, out = {}, []
        for d, x in M.dropna(subset=[sig]).groupby("day"):
            s = sgn.get(d, np.nan)
            if not np.isfinite(s) or len(x) < 10:
                continue
            x = x.assign(sc=s*x[sig]).sort_values("sc"); n = max(1, int(len(x)*0.2))
            lo, hi = x.head(n), x.tail(n)
            w = {**{a: 1/n for a in hi.symbol}, **{a: -1/n for a in lo.symbol}}
            turn = sum(abs(w.get(a, 0) - prev.get(a, 0)) for a in set(w) | set(prev)); prev = w
            out.append({"day": d, "gross": hi.y1.mean() - lo.y1.mean(), "net": hi.y1.mean() - lo.y1.mean() - COST*turn})
        B = pd.DataFrame(out).set_index("day"); B["month"] = pd.to_datetime(B.index*DAY, unit="ms").strftime("%Y-%m")
        from intraday_reversal import stats
        print(f"\n=== signal {sig}: mean daily IC {ic.mean():+.3f} ===")
        for per, msk in (("DEV", (B.month >= DEV0) & (B.month < DEV1)), ("PRE", B.month < DEV0), ("OCT-NOV", B.month >= DEV1)):
            if msk.sum() >= 10:
                res[f"{sig}_{per}"] = stats(B[msk], "net", f"{per} net")
                stats(B[msk], "gross", f"{per} gross")
    # event: premium jumps above +5% from below +2%
    M["prem_prev"] = M.groupby("symbol").prem.shift(1)
    E = M[(M.prem >= 0.05) & (M.prem_prev < 0.02)].dropna(subset=["y3"])
    print(f"\nevent premium > +5% (from < +2%): n {len(E)}; next 1 d {E.y1.mean()*100:+.2f}% (median {E.y1.median()*100:+.2f}%), next 3 d {E.y3.mean()*100:+.2f}% (median {E.y3.median()*100:+.2f}%)")
    p = res["dprem_DEV"]
    passed = bool(p["lo"] > 0 and p["sharpe"] >= 1.0 and all(v > 0 for v in p["years"].values()))
    print("\nVERDICT (dprem, dev):", "PASS" if passed else "FAIL")
    res["pass"] = passed
    (OUT_DIR / "kimchi.json").write_text(json.dumps(res, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
