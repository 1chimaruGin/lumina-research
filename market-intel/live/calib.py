#!/usr/bin/env python3
"""
Recalibrate the displayed percentile against what this app has actually seen.

The percentile shipped with each model bundle (`dist`) is the out-of-fold score
distribution from the months it trained on. Live scores do not sit on that
distribution: measured over 1,886 settled spikes, only 3.1% of live rows clear
the 0.95 mark and 0.5% clear 0.99, against the 5% and 1% those labels promise.

That is not a modelling error, it is a labelling one -- but it starves the top
band. `>=0.99` held nine rows in two and a half weeks, which is too few to tell
a good month from a bad one, and made the top of the scale look like noise when
the 290-day walk-forward says the top 1% reaches +20% 52.9% of the time.

So the percentile is recomputed against a trailing 30 days of live raw scores.
Two things this deliberately does NOT do:

  * it does not look forward. The reference for a given day is built only from
    days STRICTLY BEFORE it, so a row's score never moves once written and no
    outcome is involved at any point.
  * it does not calibrate per venue. Tried and rejected: hyperliquid's raw
    scores really are lower, and giving it its own reference promoted 112 of
    its rows into the top decile and dropped precision from 37.1% to 33.9%.
    The shared reference is right -- hyperliquid spikes are mostly weaker.

`pct` and `tier2` are left exactly as they were: the 0.95 operating point is
frozen for a forward test and must keep its own series.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

WINDOW_DAYS = 30
MIN_ROWS = 300          # below this the reference is too thin to trust
COLS = ("pct_live", "pct7_live")


def ensure_columns(c) -> None:
    have = {r[1] for r in c.execute("pragma table_info(spikes)")}
    for col in COLS:
        if col not in have:
            c.execute(f"alter table spikes add column {col} real")
    c.commit()


class Reference:
    """Trailing raw-score distributions, rebuilt once per day per column."""

    def __init__(self, db):
        self.db = db
        self._cache: dict = {}

    def _dist(self, col: str, date: str):
        key = (col, date)
        if key not in self._cache:
            lo = (pd.Timestamp(date) - pd.Timedelta(days=WINDOW_DAYS)).strftime("%Y-%m-%d")
            rows = self.db.execute(
                f"select {col} from spikes where date >= ? and date < ? "
                f"and {col} is not null", (lo, date)).fetchall()
            a = np.sort(np.array([r[0] for r in rows], dtype=float))
            self._cache[key] = a if len(a) >= MIN_ROWS else None
        return self._cache[key]

    def pct(self, col: str, date: str, score) -> float | None:
        """Where `score` sits among the previous 30 days of live scores.
        None while the app has not been running long enough to say."""
        if score is None:
            return None
        a = self._dist(col, date)
        if a is None:
            return None
        return float(np.searchsorted(a, float(score))/len(a))


def backfill(db) -> dict:
    """Fill pct_live / pct7_live for rows already written, using the same
    causal reference the live path uses. Safe to re-run."""
    ensure_columns(db)
    done = {}
    for col, out in zip(("score_big", "score_7d"), COLS):
        ref = Reference(db)
        rows = db.execute(
            f"select venue, symbol, ts, date, {col} from spikes "
            f"where {col} is not null and {out} is null order by ts").fetchall()
        upd = [(ref.pct(col, r[3], r[4]), r[0], r[1], r[2]) for r in rows]
        upd = [u for u in upd if u[0] is not None]
        db.executemany(f"update spikes set {out}=? where venue=? and symbol=? and ts=?", upd)
        db.commit()
        done[out] = len(upd)
    return done


if __name__ == "__main__":
    import sqlite3
    from .common import DB_PATH
    c = sqlite3.connect(DB_PATH, timeout=30)
    print(backfill(c))
