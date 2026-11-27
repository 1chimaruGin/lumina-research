#!/usr/bin/env python3
"""
Day-by-day spike scan for ONE exchange, from its stored 1-minute bars.

    python venue_scan.py bybit --from 2026-07-16 --to 2026-09-16 --top 10

Same conditions, outcomes and chart encoding as month_daily.py (which only reads
the Binance store), so the pages are comparable: both readings >= 50x, the
exchange's own dollar floor, no stablecoins, no top-50 coins, every qualifying
spike its own row, the day's top N tokens ranked by peak after.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from live.common import (AFTER, MA_N, MIN, THR, VENUE_FLOOR, Bars, VenueBars,  # noqa: E402
                         encode_chart, outcome)
from live.venues import coin as coin_of                        # noqa: E402
from vss.config import DATA_DIR, OUT_DIR                       # noqa: E402
from weekly_spikes import exclusion_set                        # noqa: E402


def symbols_for(venue):
    if venue == "binance":
        return sorted(p.name[:-len("-1m.parquet")] for p in (DATA_DIR/"klines/um").glob("*-1m.parquet"))
    return sorted(p.name[:-len("-1m.parquet")]
                  for p in (DATA_DIR/"klines"/venue).glob("*-1m.parquet"))


def base_of(venue, sym):
    if venue == "okx":
        return coin_of(sym.split("-")[0])
    b = sym[:-4] if sym.endswith("USDT") else sym
    if venue == "hyperliquid" and b.startswith("k") and b[1:2].isupper():
        b = b[1:]
    return coin_of(b)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("venue", choices=list(VENUE_FLOOR))
    ap.add_argument("--from", dest="d0", default="2026-07-16")
    ap.add_argument("--to", dest="d1", default="2026-09-16")
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--thr", type=float, default=THR)
    ap.add_argument("--min-qv", type=float, default=None)
    ap.add_argument("--no-candles", action="store_true")
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    floor = a.min_qv if a.min_qv is not None else VENUE_FLOOR[a.venue]
    t0 = int(pd.Timestamp(a.d0, tz="UTC").timestamp()*1000)
    t1 = int(pd.Timestamp(a.d1, tz="UTC").timestamp()*1000) + 86_399_000
    bars = Bars() if a.venue == "binance" else VenueBars(a.venue)
    majors, stables = exclusion_set(50)
    excluded = {x.upper() for x in set(majors) | set(stables)}

    syms = [s for s in symbols_for(a.venue) if base_of(a.venue, s) not in excluded]
    print(f"{a.venue}: {len(syms)} symbols, {a.d0} .. {a.d1}, floor ${floor:,.0f}", flush=True)
    hits = []
    for k, sym in enumerate(syms, 1):
        d = bars.get(sym, t0 - 20*MIN, t1 + (AFTER + 3)*MIN)
        if len(d) < MA_N + 2:
            continue
        v = d.volume.to_numpy(float)
        s = pd.Series(v)
        prev = s.shift(1).to_numpy()
        ma = s.shift(1).rolling(MA_N, min_periods=MA_N).mean().to_numpy()
        with np.errstate(divide="ignore", invalid="ignore"):
            r5 = np.where(prev > 0, v/prev, np.nan)
            r1 = np.where(ma > 0, v/ma, np.nan)
        qv = d.quote_volume.to_numpy(float)
        ts = d.ts.to_numpy()
        ok = (ts >= t0) & (ts <= t1) & (r5 >= a.thr) & (r1 >= a.thr) & (qv >= floor)
        ok = np.nan_to_num(ok, nan=0).astype(bool)
        for i in np.flatnonzero(ok):
            oc = outcome(d, int(ts[i]))
            if not oc or oc.get("entry") is None:
                continue
            hits.append({"symbol": sym, "coin": base_of(a.venue, sym), "ts": int(ts[i]),
                         "day": int(ts[i])//86_400_000, "r5": float(r5[i]), "r1": float(r1[i]),
                         "qv": float(qv[i]), **{k2: oc.get(k2) for k2 in
                         ("spike_hi", "spike_cl", "max_gain", "min_draw", "worst_pre",
                          "worst_post", "peak_min", "end_ret", "bars")}})
        if k % 100 == 0:
            print(f"  {k}/{len(syms)} symbols, {len(hits)} spikes", flush=True)
    H = pd.DataFrame(hits)
    if H.empty:
        sys.exit("no qualifying spikes")
    days = []
    for day, g in H.groupby("day"):
        order = (g.groupby("symbol").max_gain.max()
                  .sort_values(ascending=False, na_position="last").index[:a.top])
        toks = []
        for rank, sym in enumerate(order, 1):
            sp = g[g.symbol == sym].sort_values("ts")
            all_ts = sp.ts.astype(int).tolist()
            for n, r in enumerate(sp.itertuples(), 1):
                cw = []
                if not a.no_candles:
                    d = bars.get(sym, r.ts - 7*60*MIN, r.ts + (AFTER + 3)*MIN)
                    cw = encode_chart(d, int(r.ts), all_ts, n) or []
                toks.append({"rank": rank, "symbol": sym, "coin": r.coin, "r5": r.r5, "r1": r.r1,
                             "qv": r.qv, "n_spikes": len(sp), "spike_no": n, "spike_ts": int(r.ts),
                             "stats": {"max_gain": r.max_gain, "min_draw": r.min_draw,
                                       "worst_pre": r.worst_pre, "worst_post": r.worst_post,
                                       "peak_min": int(r.peak_min or 0), "end_ret": r.end_ret,
                                       "hours_after": round((r.bars or 0)/60, 1),
                                       "spike_hi": r.spike_hi, "spike_cl": r.spike_cl},
                             "candles": cw})
        days.append({"day": int(day), "date": datetime.fromtimestamp(day*86400, timezone.utc).strftime("%Y-%m-%d"),
                     "n_qualified": int(g.symbol.nunique()), "n_spikes_day": int(len(g)), "tokens": toks})
    days.sort(key=lambda x: x["day"], reverse=True)
    out = a.out or f"{a.venue}_two_month"
    payload = {"generated": pd.Timestamp.now(tz="UTC").isoformat(), "venue": a.venue,
               "from": a.d0, "to": max(d["date"] for d in days), "threshold": a.thr,
               "min_qv": floor, "exclude_top": 50, "excluded": 0, "top": a.top,
               "every_spike": True, "rank": "peak", "days": days}
    (OUT_DIR / f"{out}.json").write_text(json.dumps(payload))
    print(f"{len(days)} days, {sum(len(d['tokens']) for d in days)} rows, "
          f"{H.symbol.nunique()} tokens -> {out}.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
