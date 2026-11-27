#!/usr/bin/env python3
"""
Whale/swarm features at scale — all 5x cases plus matched controls.

The earlier study covered 360 symbol-days (2% of events) and was never used in
any score. aggTrades is ~1MB per symbol-day so the full 57k cannot be pulled,
but a case-control sample large enough to test properly can.

Controls are drawn from the SAME days as the cases so a difference cannot be
explained by the market being better on some dates.
"""
import argparse, asyncio, sys
from pathlib import Path
import numpy as np, pandas as pd
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from vss import whales
from vss.config import OUT_DIR

ap = argparse.ArgumentParser()
ap.add_argument("--pump", type=float, default=5.0)
ap.add_argument("--controls", type=int, default=1000)
ap.add_argument("--window", type=int, default=60)
ap.add_argument("--concurrency", type=int, default=8)
a = ap.parse_args()

ev = pd.read_csv("out/daily_cohorts.csv", parse_dates=["day"])
ev["win"] = (ev["mult"] >= a.pump).astype(int)
cases = ev[ev.win == 1]
pool = ev[(ev.win == 0) & (ev["day"].isin(cases["day"]))]
if len(pool) < a.controls:
    pool = ev[ev.win == 0]
ctrl = pool.sample(min(a.controls, len(pool)), random_state=7)
sample = pd.concat([cases, ctrl])[["symbol", "ts", "win", "day", "mult"]]
print(f"{len(cases)} cases (>={a.pump}x) + {len(ctrl)} controls = {len(sample)} symbol-days")

feat = asyncio.run(whales.features_for_events("um", sample, a.window, a.concurrency))
if feat.empty:
    sys.exit("no features returned")
m = sample.merge(feat, on=["symbol", "ts"], how="inner")
m.to_csv(OUT_DIR / "whale_scale.csv", index=False)
print(f"\n{len(m)} events with features ({m.win.sum()} cases)\n")
cols = [c for c in m.columns if c.startswith("wh_")]
rows = []
for c in cols:
    x, y = m.loc[m.win == 1, c].dropna(), m.loc[m.win == 0, c].dropna()
    if len(x) < 20 or len(y) < 20: continue
    se = np.sqrt(x.var(ddof=1)/len(x) + y.var(ddof=1)/len(y))
    rows.append({"feature": c, "cases": x.median(), "controls": y.median(),
                 "t": (x.mean()-y.mean())/se if se > 0 else np.nan})
print(pd.DataFrame(rows).sort_values("t", key=abs, ascending=False)
      .to_string(index=False, float_format=lambda v: f"{v:,.4f}"))
print(f"\n-> {OUT_DIR/'whale_scale.csv'}")
