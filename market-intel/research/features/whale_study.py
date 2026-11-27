#!/usr/bin/env python3
"""
Case-control study: does whale/swarm flow separate the spikes that run?

    python whale_study.py --pump 2 --cases 150 --controls 300

Cases are spike-days that went on to reach the target multiple; controls are a
random sample of spike-days that did not. aggTrades is ~1MB per symbol-day, so
pulling every event is tens of GB — a matched sample is the right shape.

Controls are drawn from the SAME days as the cases wherever possible, so a
comparison cannot be won by the market simply being better on some dates.
"""
import argparse, asyncio, sys
from pathlib import Path
import numpy as np, pandas as pd
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from vss import whales
from vss.config import OUT_DIR

ap = argparse.ArgumentParser()
ap.add_argument("--pump", type=float, default=2.0)
ap.add_argument("--cases", type=int, default=150)
ap.add_argument("--controls", type=int, default=300)
ap.add_argument("--window", type=int, default=60)
ap.add_argument("--concurrency", type=int, default=6)
a = ap.parse_args()

ev = pd.read_csv("out/daily_cohorts.csv", parse_dates=["day"])
ev["win"] = (ev["mult"] >= a.pump).astype(int)
rng = np.random.default_rng(7)
cases = ev[ev.win == 1]
cases = cases.sample(min(a.cases, len(cases)), random_state=7)
pool = ev[(ev.win == 0) & (ev["day"].isin(cases["day"]))]
if len(pool) < a.controls:
    pool = ev[ev.win == 0]
ctrl = pool.sample(min(a.controls, len(pool)), random_state=7)
sample = pd.concat([cases, ctrl])[["symbol", "ts", "win", "day", "mult"]]
print(f"{len(cases)} cases (>= {a.pump}x) + {len(ctrl)} controls "
      f"= {len(sample)} symbol-days to fetch")

feat = asyncio.run(whales.features_for_events("um", sample, a.window, a.concurrency))
if feat.empty:
    sys.exit("no whale features returned")
m = sample.merge(feat, on=["symbol", "ts"], how="inner")
m.to_csv(OUT_DIR / "whale_study.csv", index=False)
print(f"\n{len(m)} events with features ({m.win.sum()} cases)\n")

cols = [c for c in m.columns if c.startswith("wh_")]
rows = []
for c in cols:
    x, y = m.loc[m.win == 1, c].dropna(), m.loc[m.win == 0, c].dropna()
    if len(x) < 10 or len(y) < 10:
        continue
    se = np.sqrt(x.var(ddof=1)/len(x) + y.var(ddof=1)/len(y))
    rows.append({"feature": c, "cases": x.median(), "controls": y.median(),
                 "ratio": x.median()/y.median() if y.median() else np.nan,
                 "t": (x.mean()-y.mean())/se if se > 0 else np.nan})
r = pd.DataFrame(rows).sort_values("t", key=abs, ascending=False)
print(r.to_string(index=False, float_format=lambda v: f"{v:,.4f}"))
print(f"\n|t| >= 2 is the bar. cases={m.win.sum()} controls={(1-m.win).sum()}")
print(f"-> {OUT_DIR / 'whale_study.csv'}")
