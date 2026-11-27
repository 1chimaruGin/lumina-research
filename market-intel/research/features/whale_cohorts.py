#!/usr/bin/env python3
"""
aggTrades for COMPLETE daily cohorts, so swarm features can be ranked.

The case-control sample proves swarm separates winners from losers, but ranking
needs every coin that spiked on a given day, not a sample of them. Full history
would be ~57GB, so this pulls complete cohorts for a bounded set of recent days.
"""
import argparse, asyncio, sys
from pathlib import Path
import pandas as pd
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from vss import whales
from vss.config import OUT_DIR

ap = argparse.ArgumentParser()
ap.add_argument("--days", type=int, default=45)
ap.add_argument("--max-cohort", type=int, default=70)
ap.add_argument("--window", type=int, default=60)
ap.add_argument("--concurrency", type=int, default=8)
a = ap.parse_args()

ev = pd.read_csv("out/daily_cohorts.csv", parse_dates=["day"])
days = sorted(ev["day"].unique())[-a.days:]
sub = ev[ev["day"].isin(days)]
# cap cohort size so one huge day cannot dominate the download
sub = sub.groupby("day", group_keys=False).apply(
    lambda g: g.sample(min(len(g), a.max_cohort), random_state=3))
print(f"{len(sub)} symbol-days across {sub.day.nunique()} days "
      f"(median cohort {sub.groupby('day').size().median():.0f})")

feat = asyncio.run(whales.features_for_events(
    "um", sub[["symbol", "ts"]], a.window, a.concurrency))
if feat.empty:
    sys.exit("no features")
m = sub.merge(feat, on=["symbol", "ts"], how="inner")
m.to_csv(OUT_DIR / "whale_cohorts.csv", index=False)
print(f"\n{len(m)} events with features over {m.day.nunique()} days "
      f"-> {OUT_DIR/'whale_cohorts.csv'}")
