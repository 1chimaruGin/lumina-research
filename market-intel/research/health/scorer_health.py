#!/usr/bin/env python3
"""
Scorer health check (RESEARCH.md §4.17).

    python research/health/scorer_health.py         # writes out/scorer_health.json, out/market_daily_up10.parquet

1. TREND   per month, Nov 2024 -> Sep 2026 (walk-forward research scores) + live Sep 14 -> Oct 18:
           top-15% (within-month pct >= 0.85) +10% hit rate, all-spike rate, lift, AUC(score -> hit10),
           agent EV of the pool. Slope of lift / AUC over time with a month bootstrap.
2. PARITY  the same spikes scored by research (walk-forward) and live: score correlation, top-15%
           overlap, and the hit rate of each selection (Sep 11-30, where both exist).
3. REGIME  market activity = share of coins with an intraday +10% UTC day (1-min store, majors/stables
           excluded); trailing-7-day value known before each spike. Lift and agent EV by regime tercile.
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import json
import sqlite3
import warnings

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
from sklearn.metrics import roc_auc_score

from live.common import DB_PATH
from vss import klines
from vss.config import OUT_DIR
from weekly_spikes import exclusion_set

warnings.filterwarnings("ignore")
DAY = 86_400_000


def market_daily() -> pd.DataFrame:
    cache = OUT_DIR / "market_daily_up10.parquet"
    if cache.exists():
        M = pd.read_parquet(cache)
        if M.day.max() >= (pd.Timestamp.utcnow().value // 10**6) // DAY - 3:
            return M
    maj, stab = exclusion_set(50); ex = {x.upper() for x in set(maj) | set(stab)}
    rows = []
    for s in klines.stored_symbols("um"):
        if s[:-4].upper() in ex:
            continue
        t = pq.read_table(klines.store_path("um", s), columns=["ts", "open", "high"]).to_pandas()
        if t.empty:
            continue
        t["day"] = t.ts // DAY
        g = t.groupby("day").agg(o=("open", "first"), h=("high", "max"), n=("ts", "size"))
        g = g[g.n >= 1380]
        rows.append(pd.DataFrame({"day": g.index.to_numpy(), "up10": (g.h >= g.o*1.10).to_numpy()}))
    M = pd.concat(rows).groupby("day").agg(coins=("up10", "size"), up10=("up10", "mean")).reset_index()
    M.to_parquet(cache)
    return M


def stats(g, pkey="pct"):
    top = g[g[pkey] >= 0.85]
    y = (g.max_gain >= 0.10).astype(int)
    auc = roc_auc_score(y, g.score) if y.nunique() == 2 and len(g) > 50 else np.nan
    a = (g.max_gain >= .10).mean(); t = (top.max_gain >= .10).mean() if len(top) else np.nan
    return {"n": len(g), "top_n": len(top), "all_hit10": a, "top_hit10": t, "lift": t/a if a else np.nan, "auc": auc,
            "agent": top.agent.mean() if "agent" in top and top.agent.notna().any() else np.nan}


def slope_ci(y, n_=4000, seed=0):
    y = np.asarray(y, float); x = np.arange(len(y)); ok = ~np.isnan(y); x, y = x[ok], y[ok]
    b = np.polyfit(x, y, 1)[0]; rng = np.random.default_rng(seed); out = []
    for _ in range(n_):
        k = rng.integers(0, len(x), len(x))
        if len(np.unique(x[k])) > 2:
            out.append(np.polyfit(x[k], y[k], 1)[0])
    return float(b), float(np.percentile(out, 2.5)), float(np.percentile(out, 97.5))


def main() -> int:
    res = {}
    # ---------------------------------------------------------------- trend
    B = pd.read_parquet(OUT_DIR / "backfill_scored.parquet")[["symbol", "ts", "month", "score", "max_gain"]]
    B = B[B.score.notna() & B.max_gain.notna()].copy()
    B["pct"] = B.groupby("month").score.rank(pct=True)
    O = pd.read_parquet(OUT_DIR / "horizon_selector_rows.parquet")[["symbol", "ts", "agent"]]
    B = B.merge(O, on=["symbol", "ts"], how="left")
    T = pd.DataFrame({m: stats(g) for m, g in B.groupby("month")}).T
    T = T[T.index >= "2024-11"]
    c = sqlite3.connect(DB_PATH)
    L = pd.read_sql("select symbol, ts, score, pct_live, max_gain, final from spikes where venue='binance' and score is not null and final = 1", c)
    L["month"] = pd.to_datetime(L.ts, unit="ms").dt.strftime("%Y-%m")
    L = L.merge(pd.read_sql("select l.symbol, l.spike_ts as ts, l.realized as agent from agent_log l where l.action in ('trail_exit','cut','horizon')", c)
                .drop_duplicates(["symbol", "ts"]), on=["symbol", "ts"], how="left")
    Lw = L[L.ts >= int(pd.Timestamp("2026-09-14").timestamp()*1000)]
    live = {"live Sep14-Oct18 (pct_live)": stats(Lw.rename(columns={"pct_live": "pct"})),
            "live Oct (pct_live)": stats(L[L.month == "2026-10"].rename(columns={"pct_live": "pct"})),
            "live Oct (true month rank)": stats(L[L.month == "2026-10"].assign(pct=lambda d: d.score.rank(pct=True)))}
    pd.set_option("display.width", 200)
    show = lambda D: D.assign(**{k: (D[k].astype(float)*100).round(1) for k in ("all_hit10", "top_hit10", "agent")}, lift=D.lift.astype(float).round(2), auc=D.auc.astype(float).round(3))
    print("=== 1. TREND: research walk-forward by month ==="); print(show(T).to_string())
    print("\n--- live ---"); print(show(pd.DataFrame(live).T).to_string())
    h1, h2 = T.iloc[:len(T)//2], T.iloc[len(T)//2:]
    res["trend"] = {"monthly": T.astype(float).reset_index().rename(columns={"index": "month"}).to_dict("records"),
                    "live": {k: {a: float(b) for a, b in v.items()} for k, v in live.items()},
                    "lift_slope_per_month": slope_ci(T.lift), "auc_slope_per_month": slope_ci(T.auc), "top_hit_slope_per_month": slope_ci(T.top_hit10),
                    "first_half": {"months": f"{h1.index[0]}..{h1.index[-1]}", "lift": float(h1.lift.astype(float).median()), "auc": float(h1.auc.astype(float).median()), "top_hit10": float(h1.top_hit10.astype(float).median())},
                    "second_half": {"months": f"{h2.index[0]}..{h2.index[-1]}", "lift": float(h2.lift.astype(float).median()), "auc": float(h2.auc.astype(float).median()), "top_hit10": float(h2.top_hit10.astype(float).median())}}
    tr = res["trend"]
    print(f"\nslope per month: lift {tr['lift_slope_per_month'][0]:+.3f} [{tr['lift_slope_per_month'][1]:+.3f},{tr['lift_slope_per_month'][2]:+.3f}]   "
          f"AUC {tr['auc_slope_per_month'][0]:+.4f} [{tr['auc_slope_per_month'][1]:+.4f},{tr['auc_slope_per_month'][2]:+.4f}]   "
          f"top hit10 {tr['top_hit_slope_per_month'][0]*100:+.2f}pp [{tr['top_hit_slope_per_month'][1]*100:+.2f},{tr['top_hit_slope_per_month'][2]*100:+.2f}]")
    print(f"halves: {tr['first_half']}  vs  {tr['second_half']}")
    # --------------------------------------------------------------- parity
    P = B[(B.ts >= int(pd.Timestamp("2026-09-11").timestamp()*1000))].merge(
        L[["symbol", "ts", "score", "pct_live"]].rename(columns={"score": "score_live"}), on=["symbol", "ts"], how="inner")
    if len(P) > 30:
        rs = P.score.corr(P.score_live, method="spearman")
        P["pct_r"] = P.score.rank(pct=True); P["pct_l"] = P.score_live.rank(pct=True)
        tr_, tl_ = P[P.pct_r >= .85], P[P.pct_l >= .85]
        ov = len(set(tr_.index) & set(tl_.index))/max(len(tr_), 1)
        res["parity"] = {"n": int(len(P)), "spearman": float(rs), "top15_overlap": ov,
                         "research_top_hit10": float((tr_.max_gain >= .1).mean()), "live_top_hit10": float((tl_.max_gain >= .1).mean()),
                         "live_pct_live_share_ge85": float((P.pct_live >= .85).mean())}
        print(f"\n=== 2. PARITY (Sep 11-30, same {len(P)} spikes) ===\n  spearman(research score, live score) {rs:.3f}   top-15% overlap {ov*100:.0f}%   "
              f"hit10: research top {res['parity']['research_top_hit10']*100:.0f}% vs live top {res['parity']['live_top_hit10']*100:.0f}%   share with pct_live>=0.85: {res['parity']['live_pct_live_share_ge85']*100:.0f}%")
    # --------------------------------------------------------------- regime
    M = market_daily().sort_values("day")
    M["trail7"] = M.up10.rolling(7, min_periods=5).mean().shift(1)          # last 7 COMPLETE days before the spike's day
    allS = pd.concat([B[["ts", "month", "score", "pct", "max_gain", "agent"]],
                      L[L.ts >= int(pd.Timestamp("2026-10-01").timestamp()*1000)].rename(columns={"pct_live": "pct"})[["ts", "month", "score", "pct", "max_gain", "agent"]]])
    allS["day"] = allS.ts // DAY
    allS = allS.merge(M[["day", "trail7"]], on="day", how="left")
    allS = allS[allS.trail7.notna() & (allS.month >= "2024-11")]
    q = allS.trail7.quantile([1/3, 2/3]).to_numpy()
    allS["regime"] = np.select([allS.trail7 <= q[0], allS.trail7 <= q[1]], ["quiet", "normal"], "active")
    R = pd.DataFrame({k: stats(g) for k, g in allS.groupby("regime")}).T.loc[["quiet", "normal", "active"]]
    R["trail7_range"] = [f"<= {q[0]*100:.1f}%", f"{q[0]*100:.1f}-{q[1]*100:.1f}%", f"> {q[1]*100:.1f}%"]
    print(f"\n=== 3. REGIME: market share of coins with a +10% day, trailing 7 complete days ===")
    print(show(R.drop(columns=["trail7_range"])).assign(range=R.trail7_range).to_string())
    last = M.dropna().tail(1)
    print(f"  current trailing-7 value: {float(last.trail7.iloc[0])*100:.1f}% (day {pd.Timestamp(int(last.day.iloc[0]), unit='D').date()})")
    res["regime"] = {"cuts": [float(x) for x in q], "by_regime": R.drop(columns=["trail7_range"]).astype(float).to_dict("index"), "current_trail7": float(last.trail7.iloc[0])}
    (OUT_DIR / "scorer_health.json").write_text(json.dumps(res, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
