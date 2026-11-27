#!/usr/bin/env python3
"""
What do +30% days have in common?

    python pump_patterns.py

Descriptive analysis of 4,045 single-day pumps across 766 days. Five questions,
in the order that matters:

  1 CLUSTERING   are these independent coin events, or market events that sweep
                 many coins at once? Median 4 a day against a maximum of 50, and
                 102 days with none at all, already suggests the second.
  2 CONTEXT      what is the rest of the tape doing — BTC, breadth, positioning,
                 open interest — on heavy days versus quiet ones?
  3 THE COIN     how does a pumping coin differ from the universe it was drawn
                 from, going in?
  4 PRECURSORS   what happens in the days BEFORE, and does any of it separate a
                 pump from a normal day?
  5 AFTER        does it hold, continue, or retrace?

Comparisons are against the same-day universe wherever a coin-level claim is
made, because "small coins pump more" and "it was a day when everything pumped"
are different statements and the raw comparison confuses them.
"""

from __future__ import annotations

import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
warnings.filterwarnings("ignore")

from vss.config import DATA_DIR, OUT_DIR                       # noqa: E402

D = pd.read_parquet(DATA_DIR / "daily_panel.parquet")
M = pd.read_parquet(DATA_DIR / "market_daily.parquet")
ev = D[D.is_pump == 1]
print(f"{len(D):,} coin-days | {len(ev):,} pumps | {len(M)} days\n")

print("=" * 68)
print("1. CLUSTERING — are pumps independent, or market-wide sweeps?")
print("=" * 68)
n = M["n_pump"].to_numpy()
print(f"  pumps per day: mean {n.mean():.1f}  median {np.median(n):.0f}  "
      f"max {n.max():.0f}  std {n.std():.1f}")
print(f"  Poisson would give std {np.sqrt(n.mean()):.1f} — "
      f"observed is {n.std()/np.sqrt(n.mean()):.1f}x that "
      f"({'CLUSTERED' if n.std() > 1.5*np.sqrt(n.mean()) else 'independent'})")
q = np.percentile(n, [50, 75, 90, 95, 99])
top10 = M.nlargest(int(len(M)*0.10), "n_pump")["n_pump"].sum()
print(f"  daily count percentiles: p50 {q[0]:.0f}  p75 {q[1]:.0f}  "
      f"p90 {q[2]:.0f}  p95 {q[3]:.0f}  p99 {q[4]:.0f}")
print(f"  the busiest 10% of days hold {100*top10/n.sum():.0f}% of ALL pumps")
print(f"  {(n == 0).sum()} days ({100*(n==0).mean():.0f}%) had none at all")
ac = pd.Series(n).autocorr(1)
print(f"  day-to-day autocorrelation {ac:+.3f} — "
      f"{'pump days come in runs' if ac > 0.2 else 'little persistence'}")

print("\n" + "=" * 68)
print("2. MARKET CONTEXT — what does the tape look like on heavy days?")
print("=" * 68)
M["band"] = pd.cut(M["n_pump"], [-1, 0, 2, 5, 10, 1000],
                   labels=["0", "1-2", "3-5", "6-10", "11+"])
cols = ["btc_ret", "btc_ret_prior_7d", "btc_rvol_30d", "pct_up", "med_ret",
        "med_gar", "med_oi_chg"]
g = M.groupby("band", observed=True)[cols].median()
g["days"] = M.groupby("band", observed=True).size()
print(f"  {'pumps':<7}{'days':>6}{'BTC ret':>10}{'BTC 7d':>9}{'BTC vol':>9}"
      f"{'% up':>8}{'med ret':>9}{'acct r':>8}{'OI chg':>9}")
for b, r in g.iterrows():
    print(f"  {str(b):<7}{int(r['days']):>6}{r['btc_ret']*100:>9.2f}%"
          f"{r['btc_ret_prior_7d']*100:>8.1f}%{r['btc_rvol_30d']*100:>8.2f}%"
          f"{r['pct_up']*100:>7.0f}%{r['med_ret']*100:>8.2f}%"
          f"{r['med_gar']:>8.2f}{r['med_oi_chg']*100:>8.2f}%")

print("\n  correlation of daily pump COUNT with:")
for c in cols + ["tot_qv"]:
    x = M[["n_pump", c]].dropna()
    if len(x) > 100:
        r = np.corrcoef(x["n_pump"], x[c])[0, 1]
        print(f"    {c:<20}{r:+.3f}")

print("\n  BTC direction on pump-heavy days (11+ pumps):")
heavy = M[M["n_pump"] >= 11]; quiet = M[M["n_pump"] <= 2]
for lab, s in (("heavy", heavy), ("quiet", quiet)):
    up = (s["btc_ret"] > 0).mean() * 100
    print(f"    {lab:<7} n={len(s):>3}  BTC up on {up:.0f}% of them  "
          f"median BTC move {s['btc_ret'].median()*100:+.2f}%  "
          f"|BTC| {s['btc_ret'].abs().median()*100:.2f}%")

print("\n" + "=" * 68)
print("3. THE COIN — pumpers vs the universe, going in")
print("=" * 68)
feats = ["age_days", "mcap_proxy", "qv_ma20", "rvol_30d", "ret_prior_7d",
         "ret_prior_30d", "dd_from_30d_high", "oi_usd", "global_acct_ratio",
         "has_spot", "qv_ratio"]
print(f"  {'feature':<20}{'pumped':>14}{'others':>14}{'ratio':>9}{'t':>8}")
rows = []
for c in feats:
    if c not in D:
        continue
    x = ev[c].dropna(); y = D[D.is_pump == 0][c].dropna()
    if len(x) < 100 or len(y) < 100:
        continue
    se = np.sqrt(x.var(ddof=1)/len(x) + y.var(ddof=1)/len(y))
    t = (x.mean() - y.mean())/se if se > 0 else np.nan
    mx, my = x.median(), y.median()
    rat = mx/my if my not in (0,) and np.isfinite(my) and my != 0 else np.nan
    print(f"  {c:<20}{mx:>14,.4f}{my:>14,.4f}{rat:>9.2f}{t:>8.1f}")
    rows.append({"feature": c, "pumped": mx, "others": my, "t": t})
pd.DataFrame(rows).to_csv(OUT_DIR / "pump_coin_features.csv", index=False)

print("\n  same comparison WITHIN each day (removes the market-wide effect):")
for c in ("mcap_proxy", "qv_ma20", "age_days", "rvol_30d", "has_spot"):
    if c not in D:
        continue
    r = D.dropna(subset=[c]).copy()
    r["pct"] = r.groupby("day")[c].rank(pct=True)
    a = r[r.is_pump == 1]["pct"].mean()
    print(f"    {c:<20} pumpers sit at the {a*100:.0f}th percentile of "
          f"their own day's universe")

print("\n" + "=" * 68)
print("4. PRECURSORS — the days before")
print("=" * 68)
for c in ("qv_ratio", "ret_prior_1d", "ret_prior_7d", "ret_prior_30d",
          "oi_chg_prev", "dd_from_30d_high"):
    if c not in D:
        continue
    r = D.dropna(subset=[c]).copy()
    r["pct"] = r.groupby("day")[c].rank(pct=True)
    a = r[r.is_pump == 1]["pct"].mean()
    flag = "  <-- separates" if abs(a - 0.5) > 0.08 else ""
    print(f"  {c:<20} pumpers at {a*100:5.1f}th pct of their day{flag}")

print("\n" + "=" * 68)
print("5. AFTERMATH — does it hold?")
print("=" * 68)
print(f"  median intraday gain        {ev['gain_hi'].median()*100:6.1f}%")
print(f"  median close-to-open gain   {ev['ret_oc'].median()*100:6.1f}%")
print(f"  median given back from high {ev['gave_back'].median()*100:6.1f}%")
held = (ev["ret_oc"] >= 0.30).mean() * 100
print(f"  closed still >= +30%        {held:6.1f}% of pumps")
print(f"  next-day return, median     {ev['ret_next_1d'].median()*100:6.2f}%  "
      f"(universe {D['ret_next_1d'].median()*100:+.2f}%)")
print(f"  next-7d return, median      {ev['ret_next_7d'].median()*100:6.2f}%  "
      f"(universe {D['ret_next_7d'].median()*100:+.2f}%)")
print(f"  reached another +30% within 7d: "
      f"{(ev['fwd7_hi_gain'] >= 0.30).mean()*100:.1f}%  "
      f"(universe {(D['fwd7_hi_gain'] >= 0.30).mean()*100:.1f}%)")
M.to_csv(OUT_DIR / "market_daily.csv", index=False)
print(f"\n-> {OUT_DIR / 'pump_coin_features.csv'}")
