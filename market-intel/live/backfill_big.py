#!/usr/bin/env python3
"""
Score spikes already in the database with the size model.

    python -m live.backfill_big

Rows written before the size model existed have no percentile.  Their features
were stored at detection, so nothing needs recomputing -- they are replayed
through the month's model exactly as a live spike would be.  The everyday tier
is assigned in time order per venue per day, so its daily budget means the same
thing here as it does live.
"""

from __future__ import annotations

import json
import sqlite3
import sys

import numpy as np
import pandas as pd

from .common import DB_PATH, MIN, Bars, VenueBars
from .model import FLOW_BUDGET, MODELS, build_big
from . import featurize
from vss.config import DATA_DIR

_cache: dict = {}
_bars: dict = {}


def _opt_int(v):
    """None for a missing marker; pandas turns absent values into NaN."""
    return None if v is None or (isinstance(v, float) and np.isnan(v)) else int(v)


def bars_for(venue: str):
    if venue not in _bars:
        _bars[venue] = Bars() if venue == "binance" else VenueBars(venue)
    return _bars[venue]


def add_features(R: pd.DataFrame) -> pd.DataFrame:
    """Build features for rows that never got any -- young tokens, and venues
    whose history was too thin under the old 30-day gate."""
    spot = {p.name[:-len("-1m.parquet")]
            for p in (DATA_DIR / "klines/spot").glob("*-1m.parquet")}
    # the pool features (sofar / mkt60 / same_min / same_5min / n_today) need
    # every qualifying spike on that venue, not just the unscored ones
    with sqlite3.connect(DB_PATH, timeout=30) as pc:
        A = pd.read_sql("select venue, symbol, ts from spikes order by ts", pc)
    pool = {v: (g.ts.to_numpy(dtype="int64"), g.symbol.to_numpy(dtype=object))
            for v, g in A.groupby("venue", sort=False)}
    out, short = [], []
    for _, r in R.iterrows():
        if isinstance(r.features, str):
            out.append(r.features); short.append(None); continue
        b = bars_for(r.venue)
        d = b.get(r.symbol, int(r.ts) - (31*1440 + 15)*MIN, int(r.ts))
        f = None
        if not d.empty and int(d.ts.iloc[-1]) == int(r.ts):
            first = b.store_bounds(r.symbol)[0] or int(d.ts.iloc[0])
            coin = r.coin or r.symbol
            f = featurize.per_symbol(d, len(d) - 1, first, f"{coin}USDT" in spot)
            short.append(int(featurize.short_history(d, len(d) - 1)) if f else None)
            if f is not None:
                pts, psym = pool.get(r.venue, (np.array([], "int64"), np.array([], object)))
                prev = pts[(psym == r.symbol) & (pts < int(r.ts))]
                f.update(featurize.market(int(r.ts), pts, r.symbol, psym,
                                          int(prev[-1]) if len(prev) else None))
        else:
            short.append(None)
        out.append(json.dumps(f) if f else None)
    R = R.copy()
    R["features"], R["short_hist"] = out, short
    built = sum(1 for x, o in zip(out, R.features) if x)
    print(f"  featurized {sum(1 for x in out if x)} of {len(R)} rows", flush=True)
    return R[R.features.notna()].reset_index(drop=True)


def big_for(month: str):
    import joblib
    if month not in _cache:
        f = MODELS / f"big_{month}.joblib"
        if not f.exists():
            print(f"  building size model for {month} ...", flush=True)
            build_big(month)
        _cache[month] = joblib.load(f)
    return _cache[month]


def main() -> int:
    c = sqlite3.connect(DB_PATH, timeout=30)
    refeat = "--refeaturize" in sys.argv
    # a row needs work if EITHER score is missing -- the 7-day model was added
    # later, so most rows have pct but not pct_7d
    q = ("select rowid, venue, symbol, coin, ts, date, features from spikes "
         "where (pct is null or pct_7d is null)" +
         ("" if refeat else " and features is not null") + " order by ts")
    R = pd.read_sql(q, c)
    if refeat:
        R = add_features(R)
    if not len(R):
        print("nothing to do")
        return 0
    R["month"] = pd.to_datetime(R.ts, unit="ms").dt.strftime("%Y-%m")
    used: dict[tuple, int] = {}
    rows = []
    for m, g in R.groupby("month", sort=True):
        b = big_for(m)
        X = pd.DataFrame([json.loads(x) for x in g.features])
        miss = [f for f in b["features"] if f not in X.columns]
        for f in miss:
            X[f] = np.nan
        Xb = X[b["features"]].astype(float)
        s = b["model"].predict(Xb)
        try:                                    # the parallel 7-day score
            import joblib
            b7 = joblib.load(MODELS / f"big7_{m}.joblib")
            s7 = b7["model"].predict(X[b7["features"]].astype(float))
            d7 = b7["dist"]
            p7 = [float(np.searchsorted(d7, v)/len(d7)) for v in s7]
            t7 = ["big" if v >= b7["big_q"] else None for v in p7]
        except Exception:                                       # noqa: BLE001
            s7 = p7 = t7 = [None]*len(Xb)
        lo = b["q25"].predict(Xb) if "q25" in b else [None]*len(Xb)
        hi = b["q75"].predict(Xb) if "q75" in b else [None]*len(Xb)
        dist = b["dist"]
        for (_, r), sb, l_, h_, v7, q7, k7 in zip(g.iterrows(), s, lo, hi, s7, p7, t7):
            pct = float(np.searchsorted(dist, sb)/len(dist)) if len(dist) else None
            tier2 = None
            if pct is not None:
                if pct >= b["big_q"]:
                    tier2 = "big"
                elif b["thr_flow"] is not None and sb >= b["thr_flow"]:
                    k = (r.venue, r.date)
                    if used.get(k, 0) < FLOW_BUDGET:
                        tier2 = "flow"
                        used[k] = used.get(k, 0) + 1
            rows.append((float(sb), pct, tier2,
                         _opt_int(getattr(r, "short_hist", None)),
                         json.dumps(json.loads(r.features)),
                         None if l_ is None else float(l_),
                         None if h_ is None else float(h_),
                         None if v7 is None else float(v7),
                         None if q7 is None else float(q7), k7, int(r.rowid)))
        print(f"  {m}: {len(g)} rows  (missing features filled: {len(miss)})", flush=True)
    c.executemany("update spikes set score_big=?, pct=?, tier2=?, short_hist=?, "
                  "features=?, pred_lo=?, pred_hi=?, score_7d=?, pct_7d=?, "
                  "tier_7d=? where rowid=?", rows)
    c.commit()
    n_big = sum(1 for r in rows if r[2] == "big")
    n_flow = sum(1 for r in rows if r[2] == "flow")
    print(f"scored {len(rows)} rows: {n_flow} everyday tier, {n_big} monster watch")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
