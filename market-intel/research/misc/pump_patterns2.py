#!/usr/bin/env python3
"""
Pump-day study, part 2: timing, news, and whether heavy days are forecastable.

    python pump_patterns2.py

Part 1 established that pumps cluster hard (day-to-day autocorrelation +0.61,
the busiest 10% of days carrying 29% of all pumps) and that the tape looks
different on heavy days. Three things follow from that and are worth measuring:

  CONTAMINATION  part 1 listed qv_ratio, mcap_proxy and dd_from_30d_high among
                 the "precursors". All three use SAME-DAY price or volume, which
                 the pump itself creates — a coin whose volume explodes during
                 its own pump is a tautology, not a leading indicator. They are
                 separated out here and the genuinely prior-day features
                 reported on their own.
  TIMING         what hour does a pump start, and does that line up with the
                 Asian session these coins actually trade in?
  FORECAST       with an autocorrelation of 0.61, tomorrow's pump count should
                 be partly knowable from today's tape. If heavy days can be
                 called in advance, that is a market-timing signal independent
                 of picking any individual coin.

News coverage exists for 85 symbols as a daily share-of-global-coverage series,
so it is tested on that subset and reported with the subset size visible.
"""

from __future__ import annotations

import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
warnings.filterwarnings("ignore")

from vss import klines                                        # noqa: E402
from vss.config import DATA_DIR, OUT_DIR                      # noqa: E402

D = pd.read_parquet(DATA_DIR / "daily_panel.parquet")
M = pd.read_parquet(DATA_DIR / "market_daily.parquet")
ev = D[D.is_pump == 1]

print("=" * 68)
print("A. WHICH 'PRECURSORS' ARE REAL?")
print("=" * 68)
PRIOR = ["age_days", "rvol_30d", "qv_ma20", "ret_prior_1d", "ret_prior_7d",
         "ret_prior_30d", "oi_chg_prev", "has_spot", "global_acct_ratio"]
SAMEDAY = ["qv_ratio", "mcap_proxy", "dd_from_30d_high"]
print("  STRICTLY PRIOR-DAY (usable as a signal):")
for c in PRIOR:
    if c not in D:
        continue
    r = D.dropna(subset=[c]).copy()
    r["pct"] = r.groupby("day")[c].rank(pct=True)
    a = r[r.is_pump == 1]["pct"].mean()
    mark = " <-- separates" if abs(a - .5) > .08 else ""
    print(f"    {c:<20} {a*100:5.1f}th pct{mark}")
print("\n  SAME-DAY (contaminated by the pump itself — NOT signals):")
for c in SAMEDAY:
    if c not in D:
        continue
    r = D.dropna(subset=[c]).copy()
    r["pct"] = r.groupby("day")[c].rank(pct=True)
    print(f"    {c:<20} {r[r.is_pump==1]['pct'].mean()*100:5.1f}th pct")

print("\n" + "=" * 68)
print("B. WHEN IN THE DAY DOES IT START?")
print("=" * 68)
sample = ev.sample(min(700, len(ev)), random_state=7)
hours, dur = [], []
cache = {}
for sym, g in sample.groupby("symbol"):
    if sym not in cache:
        if len(cache) >= 12:
            cache.pop(next(iter(cache)))
        try:
            cache[sym] = klines.load("um", sym)[["ts", "open", "high"]]
        except Exception:                                      # noqa: BLE001
            continue
    d = cache.get(sym)
    if d is None:
        continue
    TS = d["ts"].to_numpy(); O = d["open"].to_numpy(); H = d["high"].to_numpy()
    for day in g["day"].to_numpy():
        s = int(day) * 86_400_000
        i0 = int(np.searchsorted(TS, s)); i1 = int(np.searchsorted(TS, s + 86_400_000))
        if i1 - i0 < 1200:
            continue
        op = O[i0]
        if not np.isfinite(op) or op <= 0:
            continue
        seg = H[i0:i1]
        a10 = np.argmax(seg >= op * 1.10) if (seg >= op * 1.10).any() else None
        a30 = np.argmax(seg >= op * 1.30) if (seg >= op * 1.30).any() else None
        if a10 is None or a30 is None:
            continue
        hours.append(int(a10 // 60))
        dur.append(int(a30 - a10))
if hours:
    h = np.array(hours); du = np.array(dur)
    print(f"  {len(h)} pumps timed | hour the move first clears +10% (UTC)")
    hist = np.bincount(h, minlength=24)
    peak = int(np.argmax(hist))
    for blk in range(0, 24, 4):
        bar = "".join(f"{hist[x]:>5}" for x in range(blk, blk + 4))
        print(f"    {blk:02d}-{blk+3:02d}h {bar}")
    print(f"  busiest hour {peak:02d}:00 UTC "
          f"({(peak+8)%24:02d}:00 Singapore / {(peak+9)%24:02d}:00 Tokyo)")
    asian = hist[1:14].sum()
    print(f"  {100*asian/hist.sum():.0f}% of pumps start 01:00-13:59 UTC "
          f"(= 09:00-21:59 SGT, the Asian session)")
    print(f"  +10% to +30% takes: median {np.median(du):.0f} min, "
          f"p25 {np.percentile(du,25):.0f}, p75 {np.percentile(du,75):.0f}")

print("\n" + "=" * 68)
print("C. NEWS")
print("=" * 68)
try:
    N = pd.read_csv(OUT_DIR / "news_history.csv")
    N["d"] = pd.to_datetime(N["date"], format="%Y%m%dT%H%M%SZ", utc=True)
    N["day"] = (N["d"].astype("int64") // 10**6) // 86_400_000
    N = N.groupby(["symbol", "day"], as_index=False)["news_share_pct"].max()
    N = N.sort_values(["symbol", "day"])
    N["news_ma20"] = N.groupby("symbol")["news_share_pct"].transform(
        lambda s: s.shift(1).rolling(20, min_periods=5).mean())
    N["news_prev"] = N.groupby("symbol")["news_share_pct"].shift(1)
    J = D.merge(N, on=["symbol", "day"], how="inner")
    print(f"  {len(J):,} coin-days with news coverage "
          f"({J['symbol'].nunique()} coins), {int(J.is_pump.sum())} pumps")
    for c, lab in (("news_share_pct", "news SAME day"),
                   ("news_prev", "news DAY BEFORE"),
                   ("news_ma20", "news 20d average before")):
        x = J[J.is_pump == 1][c].dropna(); y = J[J.is_pump == 0][c].dropna()
        if len(x) < 30 or len(y) < 30:
            continue
        se = np.sqrt(x.var(ddof=1)/len(x) + y.var(ddof=1)/len(y))
        t = (x.mean()-y.mean())/se if se > 0 else np.nan
        print(f"    {lab:<26} pumped {x.mean():.4f}  others {y.mean():.4f}  "
              f"t={t:+.2f}")
    nz = J[J["news_share_pct"] > 0]
    if len(nz) > 200:
        print(f"    pump rate when news that day > 0: "
              f"{nz['is_pump'].mean()*100:.2f}%  vs "
              f"{J[J['news_share_pct']==0]['is_pump'].mean()*100:.2f}% when zero")
except Exception as e:                                         # noqa: BLE001
    print(f"  news unavailable: {e}")

print("\n" + "=" * 68)
print("D. CAN A HEAVY DAY BE CALLED IN ADVANCE?")
print("=" * 68)
M = M.sort_values("day").reset_index(drop=True)
for c in ["n_pump", "pct_up", "med_ret", "btc_ret", "med_gar", "med_oi_chg",
          "btc_rvol_30d"]:
    M[f"{c}_p1"] = M[c].shift(1)
M["n_pump_p3"] = M["n_pump"].shift(1).rolling(3).mean()
P = M.dropna(subset=["n_pump", "n_pump_p1", "pct_up_p1", "med_gar_p1"])
print(f"  {len(P)} usable days")
print("  correlation of TODAY's pump count with YESTERDAY's:")
for c in ["n_pump_p1", "n_pump_p3", "pct_up_p1", "med_ret_p1", "btc_ret_p1",
          "med_gar_p1", "med_oi_chg_p1", "btc_rvol_30d_p1"]:
    x = P[["n_pump", c]].dropna()
    if len(x) > 100:
        print(f"    {c:<20}{np.corrcoef(x['n_pump'], x[c])[0,1]:+.3f}")

P["band_p1"] = pd.cut(P["n_pump_p1"], [-1, 0, 2, 5, 10, 1000],
                      labels=["0", "1-2", "3-5", "6-10", "11+"])
g = P.groupby("band_p1", observed=True)["n_pump"].agg(["mean", "median", "size"])
print("\n  today's pump count, given yesterday's:")
for b, r in g.iterrows():
    print(f"    yesterday {str(b):<6} (n={int(r['size']):>3})  ->  today "
          f"mean {r['mean']:5.1f}  median {r['median']:4.0f}")
hi = P["n_pump"].quantile(0.75)
P["heavy"] = (P["n_pump"] >= hi).astype(int)
for c in ["n_pump_p1", "pct_up_p1", "med_gar_p1"]:
    P[f"q_{c}"] = pd.qcut(P[c].rank(method="first"), 4, labels=False)
    r = P.groupby(f"q_{c}")["heavy"].mean() * 100
    print(f"\n  P(heavy day, >={hi:.0f} pumps) by quartile of {c}:")
    print("    " + "  ".join(f"Q{i+1}:{v:.0f}%" for i, v in enumerate(r)))
print(f"\n  base rate of a heavy day: {P['heavy'].mean()*100:.0f}%")
