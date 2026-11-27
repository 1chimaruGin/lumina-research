#!/usr/bin/env python3
"""
Read the hyperliquid shadow model's verdict off live rows.

    python research/venues/shadow_verdict.py

Every score_hl in the database is out of sample: engine.hl_for loads hl_<month>
for the spike's own month, and hl_<month> is fitted only on rows from earlier
months. So this is a straight paired comparison against the pooled score on the
same rows -- no walk-forward needed, no leak to argue about.

The walk-forward study (train_hyperliquid.py) could not separate them: pooled
ranked better (AUC 0.671 vs 0.594) and the EV difference was +3.33pp
[-0.24, +6.81] at 2/day, gone by 4/day. That is why this runs as a shadow. Come
back when `decided` is a few hundred rows across 3+ weeks; below that the
bootstrap will not resolve anything and a point estimate will mislead.
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import sqlite3
import warnings

import numpy as np
import pandas as pd
from sklearn.metrics import roc_auc_score

warnings.filterwarnings("ignore")
ROOT = _pl.Path(__file__).resolve().parents[2]
DAY = 86_400_000
TP, SL = 0.15, 0.15


def main() -> int:
    c = sqlite3.connect(ROOT / "live" / "live.db")
    d = pd.read_sql(
        "select symbol, ts, date, score_big, pct, score_hl, pct_hl, max_gain, "
        "min_draw, end_ret, final from spikes where venue='hyperliquid' "
        "and score_hl is not null", c)
    print(f"{len(d):,} hyperliquid rows carry a shadow score")
    if d.empty:
        print("\nnone yet -- the shadow only fills on spikes detected since it "
              "was deployed. hyperliquid fires roughly 67/day, so check back "
              "tomorrow.")
        return 0
    print(f"  spanning {d.date.min()} .. {d.date.max()} ({d.date.nunique()} days)")
    g = d[(d.final == 1) & d.max_gain.notna() & d.score_big.notna()].copy()
    print(f"  {len(g):,} decided (24h elapsed) -- the comparison needs these\n")
    if len(g) < 60:
        print("too few decided rows to compare yet. Nothing to read into.")
        return 0

    g["win"] = (g.max_gain >= 0.10).astype(int)
    g["ev"] = np.where(g.min_draw <= -SL, -SL,
                       np.where(g.max_gain >= TP, TP, g.end_ret))
    g["day"] = g.ts//DAY
    nd = g.day.nunique()
    print(f"base rate {g.win.mean()*100:.1f}%   mean EV {g.ev.mean()*100:+.2f}%\n")
    print(f"  {'model':<12}{'AUC':>8}" + "".join(f"{f'EV@{n}/day':>12}" for n in (1, 2, 4)))
    for col, lbl in (("score_big", "pooled"), ("score_hl", "shadow")):
        a = roc_auc_score(g.win, g[col])
        cells = ""
        for n in (1, 2, 4):
            k = int(n*nd)
            cells += (f"{g.nlargest(k, col).ev.mean()*100:>11.2f}%"
                      if 20 <= k <= len(g) else f"{'-':>12}")
        print(f"  {lbl:<12}{a:>8.4f}{cells}")

    print("\nday-level bootstrap of the EV difference (shadow - pooled)")
    days = g.day.unique()
    rng = np.random.default_rng(0)
    for n in (2, 4):
        k = int(n*nd)
        if k < 20 or k > len(g):
            continue
        out = []
        for _ in range(2000):
            pick = rng.choice(days, len(days), replace=True)
            s = pd.concat([g[g.day == x] for x in pick], ignore_index=True)
            kk = int(n*len(pick))
            if kk < 20 or kk > len(s):
                continue
            out.append(s.nlargest(kk, "score_hl").ev.mean()
                       - s.nlargest(kk, "score_big").ev.mean())
        if not out:
            continue
        o = np.array(out)
        lo, hi = np.percentile(o, [2.5, 97.5])
        verdict = ("SHADOW WINS -- promote it" if lo > 0 else
                   "shadow loses -- retire it" if hi < 0 else
                   "still cannot tell apart -- keep accumulating")
        print(f"  @{n}/day  {o.mean()*100:+6.2f}pp  [{lo*100:+.2f}, {hi*100:+.2f}]  {verdict}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
