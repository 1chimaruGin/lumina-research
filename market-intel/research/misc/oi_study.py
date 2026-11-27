#!/usr/bin/env python3
"""
Does open interest / positioning separate the spikes that run?

    python oi_study.py --pump 2

Joins the `metrics` archive (5-min OI, top-trader and global long/short ratios,
taker volume ratio) onto every spike-day, using only values AT or BEFORE the
spike, then compares winners to losers within the same day's cohort.

This is the axis price and volume cannot see. OI rising while price sits flat
means positions are being built, not just changing hands; OI falling into a move
means it is being closed. A squeeze — the most mechanically forced pump there
is — shows up here first.
"""
import argparse, sys
from pathlib import Path
import numpy as np, pandas as pd
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from vss import metrics
from vss.config import OUT_DIR

ap = argparse.ArgumentParser()
ap.add_argument("--pump", type=float, default=2.0)
ap.add_argument("--top-k", type=int, default=3)
a = ap.parse_args()

ev = pd.read_csv("out/daily_cohorts.csv", parse_dates=["day"])
ev["win"] = (ev["mult"] >= a.pump).astype(int)
print(f"{len(ev):,} spike-days, {ev.win.sum()} reached {a.pump:g}x")

rows = []
for sym, g in ev.groupby("symbol"):
    m = metrics.load("um", sym)
    if m.empty:
        continue
    ts = m["ts"].to_numpy()
    oi = m["oi_usd"].to_numpy(float)
    tpr = m["top_pos_ratio"].to_numpy(float)
    gar = m["global_acct_ratio"].to_numpy(float)
    tkr = m["taker_ratio"].to_numpy(float)
    for _, r in g.iterrows():
        i = int(np.searchsorted(ts, r["ts"], side="right")) - 1   # at/before spike
        if i < 288:                       # need a day of prior 5-min bars
            continue
        def chg(arr, back):
            j = i - back
            return (arr[i] / arr[j] - 1.0) if j >= 0 and arr[j] > 0 else np.nan
        rows.append({
            "symbol": sym, "ts": int(r["ts"]), "day": r["day"], "win": r["win"],
            "mult": r["mult"],
            "oi_usd": oi[i],
            "oi_chg_1h": chg(oi, 12), "oi_chg_4h": chg(oi, 48),
            "oi_chg_24h": chg(oi, 288),
            "top_pos_ratio": tpr[i], "global_acct_ratio": gar[i],
            "taker_ratio": tkr[i],
            "top_pos_chg_24h": chg(tpr, 288),
            "crowd_gap": (tpr[i] - gar[i]) if np.isfinite(tpr[i]) and np.isfinite(gar[i]) else np.nan,
        })
J = pd.DataFrame(rows)
J.to_csv(OUT_DIR / "oi_study.csv", index=False)
print(f"joined OI to {len(J):,} spike-days ({J.win.sum()} winners)\n")

feats = ["oi_usd","oi_chg_1h","oi_chg_4h","oi_chg_24h","top_pos_ratio",
         "global_acct_ratio","taker_ratio","top_pos_chg_24h","crowd_gap"]
out = []
for c in feats:
    x, y = J.loc[J.win==1, c].dropna(), J.loc[J.win==0, c].dropna()
    if len(x) < 20 or len(y) < 20: continue
    se = np.sqrt(x.var(ddof=1)/len(x) + y.var(ddof=1)/len(y))
    out.append({"feature": c, "winners": x.median(), "losers": y.median(),
                "t": (x.mean()-y.mean())/se if se>0 else np.nan})
print(pd.DataFrame(out).sort_values("t", key=abs, ascending=False)
      .to_string(index=False, float_format=lambda v: f"{v:,.4f}"))

# does it rank within the day?
print(f"\nprecision@{a.top_k} within each day's cohort:")
res=[]
for c in feats:
    for asc in (True, False):
        picks, base = [], []
        for _, g in J.groupby("day"):
            g2 = g.dropna(subset=[c])
            if len(g2) < a.top_k+1: continue
            base.append(1-(1-g2.win.mean())**a.top_k)
            t = g2.nsmallest(a.top_k, c) if asc else g2.nlargest(a.top_k, c)
            picks.append(t.win.max())
        if len(picks) >= 30:
            res.append({"feature": c, "take": "lowest" if asc else "highest",
                        "days": len(picks), "hit": np.mean(picks),
                        "random": np.mean(base),
                        "lift": np.mean(picks)/max(np.mean(base),1e-9)})
R = pd.DataFrame(res).sort_values("lift", ascending=False)
print(R.head(12).to_string(index=False, float_format=lambda v: f"{v:.3f}"))
print(f"\n-> {OUT_DIR/'oi_study.csv'}")
