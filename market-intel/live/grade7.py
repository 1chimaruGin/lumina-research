#!/usr/bin/env python3
"""
Grade live spikes on the 7-day window, so the 7d score is not a prediction
nobody scores.

    python -m live.grade7            # fill in what has closed
    python -m live.grade7 --show

The app marks a spike `final` at 24h, which is the censored outcome -- 72.5% of
the eventual 50%+ runners peak on days 4-7, after the book is already closed.
This revisits each spike once its 7-day window has actually elapsed and records
the same four numbers the 24h side records, measured from the same entry:

  peak_7d     the peak after entry
  wpre_7d     worst drawdown BEFORE that peak   (the stop question)
  wpost_7d    worst drawdown AFTER it           (the giving-back question)
  tpeak_7d    which day the peak landed on

Nothing is written for a window that has not closed: a partial 7-day peak is
just a longer 24h peak wearing the wrong label, and it would bias the target
toward whatever the last few days happened to do.
"""

from __future__ import annotations

import argparse
import sqlite3

import numpy as np
import pandas as pd

from .common import DB_PATH, MIN, Bars, VenueBars, now_ms

DAY = 86_400_000
COLS = ("peak_7d", "wpre_7d", "wpost_7d", "tpeak_7d", "final_7d")
_bars: dict = {}


def bars_for(venue: str):
    if venue not in _bars:
        _bars[venue] = Bars() if venue == "binance" else VenueBars(venue)
    return _bars[venue]


def ensure_columns(c: sqlite3.Connection) -> None:
    have = {r[1] for r in c.execute("pragma table_info(spikes)")}
    for col, typ in zip(COLS, ("real", "real", "real", "real", "integer")):
        if col not in have:
            c.execute(f"alter table spikes add column {col} {typ}")
    c.commit()


def grade(venue: str, symbol: str, ts: int) -> dict | None:
    """Same entry as everywhere else: mid of the candle AFTER the spike, and
    the measurement starts from the bar after that."""
    b = bars_for(venue)
    d = b.get(symbol, ts - MIN, ts + 7*DAY + 5*MIN)
    if d.empty:
        return None
    t = d.ts.to_numpy()
    j = int(np.searchsorted(t, ts))
    if j + 2 >= len(d) or t[j] != ts:
        return None
    hi, lo = d.high.to_numpy(float), d.low.to_numpy(float)
    entry = (hi[j + 1] + lo[j + 1])/2.0
    if entry <= 0:
        return None
    k = int(np.searchsorted(t, ts + 7*DAY))
    sh, sl = hi[j + 2:k], lo[j + 2:k]
    if not len(sh):
        return None
    pk = int(np.argmax(sh))
    closed = now_ms() >= ts + 7*DAY
    return {"peak_7d": float(sh.max()/entry - 1),
            "wpre_7d": float(sl[:pk + 1].min()/entry - 1),
            "wpost_7d": float(sl[pk:].min()/entry - 1),
            "tpeak_7d": float((t[j + 2 + pk] - ts)/DAY),
            # open windows carry the peak SO FAR, flagged, so the page has
            # something true to show before day 7 rather than a blank column
            "final_7d": 1 if closed else 0}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--show", action="store_true")
    a = ap.parse_args()
    c = sqlite3.connect(DB_PATH, timeout=30)
    ensure_columns(c)

    if a.show:
        R = pd.read_sql("select venue, count(*) n, sum(final_7d=1) graded, "
                        "avg(case when final_7d=1 then peak_7d end) avg7, "
                        "avg(case when final_7d=1 then max_gain end) avg24 "
                        "from spikes group by venue", c)
        print(R.to_string(index=False))
        return 0

    # every spike old enough to have a measurable path; closed ones get
    # final_7d=1, the rest get their peak so far and stay open
    R = pd.read_sql("select rowid, venue, symbol, ts from spikes "
                    "where ts <= ? and (final_7d is null or final_7d = 0) "
                    "order by ts", c, params=(now_ms() - 30*MIN,))
    if R.empty:
        print("  nothing ready to grade")
        return 0
    print(f"  {len(R)} spikes with a closed 7-day window", flush=True)
    rows, miss = [], 0
    for _, r in R.iterrows():
        g = grade(r.venue, r.symbol, int(r.ts))
        if not g:
            miss += 1
            continue
        rows.append(tuple(g[k] for k in COLS) + (int(r.rowid),))
    if rows:
        c.executemany(
            f"update spikes set {', '.join(f'{k}=?' for k in COLS)} where rowid=?",
            rows)
        c.commit()
    print(f"  graded {len(rows)}, skipped {miss} (bars missing for the window)")
    if rows:
        G = pd.read_sql("select max_gain, peak_7d, wpre_7d, wpost_7d, tpeak_7d "
                        "from spikes where final_7d=1", c)
        print(f"  {pd.read_sql('select count(*) n from spikes where final_7d=0', c).n[0]}"
              f" still open (showing peak so far)")
        print(f"  median 24h peak {G.max_gain.median():.2%} -> "
              f"7d peak {G.peak_7d.median():.2%}")
        print(f"  median worst before {G.wpre_7d.median():.2%}, "
              f"worst after {G.wpost_7d.median():.2%}, "
              f"peak lands day {G.tpeak_7d.median():.1f}")
        print(f"  reached +20% within 7d: {(G.peak_7d >= .20).mean():.1%} "
              f"(24h: {(G.max_gain >= .20).mean():.1%})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
