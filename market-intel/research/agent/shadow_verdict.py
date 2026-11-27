#!/usr/bin/env python3
"""
Read the shadow agent's record: what agent v1 would have made on live alerts
versus the +15/-15 bracket, position by position.

    python research/agent/shadow_verdict.py

Every row of live.db agent_log is a decision the agent took on a real live
alert (>= 0.85), replayed deterministically from Binance 1-minute bars, with
fees and funding charged. A position is CLOSED when it has a terminal action
(trail_exit / cut / horizon); its bracket reference is the separate
bracket_ref row. Positions still open are listed but not scored.

Judge it only when `closed` is a few dozen and spans more than one week: the
agent's edge in the backtest is ~+0.7pp per trade with a day-level interval
of about +-0.7pp at 2,000 trades -- at 50 trades nothing is resolvable, and
one bad week (the first one was) looks like a verdict. Read the direction, the
loss size and the drawdown, not the mean.
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import sqlite3

import numpy as np
import pandas as pd

from live.common import DB_PATH


def main() -> int:
    c = sqlite3.connect(DB_PATH)
    L = pd.read_sql("select * from agent_log", c)
    if L.empty:
        print("agent_log is empty -- the shadow has not logged anything yet"); return 0
    term = L[L.action.isin(["trail_exit", "cut", "horizon"])].sort_values("at").drop_duplicates("spike_id", keep="first")
    ref = L[L.action == "bracket_ref"][["spike_id", "realized"]].rename(columns={"realized": "bracket"})
    ent = L[L.action == "enter"][["spike_id", "symbol", "spike_ts", "theta", "model"]].drop_duplicates("spike_id")
    X = ent.merge(term[["spike_id", "t", "action", "realized", "p_stop", "ret_now"]], on="spike_id", how="left").merge(ref, on="spike_id", how="left")
    X["when"] = pd.to_datetime(X.spike_ts, unit="ms").dt.strftime("%m-%d %H:%M")
    closed = X[X.realized.notna()]; open_ = X[X.realized.isna()]
    print(f"positions: {len(X)} entered, {len(closed)} closed, {len(open_)} still open   "
          f"theta {X.theta.iloc[0]}   model {X.model.iloc[0]}   first alert {X.when.min()}  last {X.when.max()}")
    if len(closed):
        both = closed[closed.bracket.notna()]
        print(f"\n=== closed ({len(closed)}) ===")
        print(f"  agent v1 : mean {closed.realized.mean()*100:+.2f}%  win {(closed.realized>0).mean()*100:.0f}%  "
              f"avg loss {closed.realized[closed.realized<0].mean()*100:+.2f}%  worst {closed.realized.min()*100:+.2f}%  best {closed.realized.max()*100:+.2f}%")
        if len(both):
            print(f"  bracket  : mean {both.bracket.mean()*100:+.2f}%  win {(both.bracket>0).mean()*100:.0f}%  (on the {len(both)} with a 24h reference)")
            d = (both.realized - both.bracket)
            print(f"  agent - bracket per trade: {d.mean()*100:+.2f}pp   (naive 95% band +-{1.96*d.std()/np.sqrt(len(d))*100:.2f}pp; days are correlated, so wider in truth)")
        print(f"  exits: {closed.action.value_counts().to_dict()}   median minutes to exit {closed.t.median():.0f}")
        print("\n  last 12 closed:")
        for r in closed.sort_values("spike_ts", ascending=False).head(12).itertuples():
            b = f"{r.bracket*100:+6.2f}%" if pd.notna(r.bracket) else "   n/a "
            print(f"    {r.when}  {r.symbol:<12} {r.action:<10} t={int(r.t):>5}  agent {r.realized*100:+6.2f}%  bracket {b}")
    if len(open_):
        print(f"\n  open: " + ", ".join(f"{r.symbol}@{r.when}" for r in open_.sort_values('spike_ts', ascending=False).head(10).itertuples()) + (" ..." if len(open_) > 10 else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
