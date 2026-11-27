#!/usr/bin/env python3
"""
Cross-exchange columns for a scanned page, from any exchange's point of view.

    python cross_offline.py bybit_two_month bybit_two_month_xv

Same logic as cross_venue.py (which only handled Binance rows): for each spike,
what the other four exchanges' 1-minute candles were doing in the same minutes —
whether the coin also spiked there, which exchange's price moved first, and how
the spike minute's dollar volume split.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from cross_venue import onset, venue_view                      # noqa: E402
from live.common import MIN, Bars, VenueBars                   # noqa: E402
from venue_scan import base_of, symbols_for                    # noqa: E402
from vss.config import OUT_DIR                                 # noqa: E402

ALL = ["binance", "bybit", "okx", "aster", "hyperliquid"]
COLS = ["ts", "open", "high", "low", "close", "volume", "quote_volume"]


def listings():
    out = {}
    for v in ALL:
        out[v] = {}
        for s in symbols_for(v):
            out[v].setdefault(base_of(v, s), s)
    return out


def main() -> int:
    src = sys.argv[1]
    dst = sys.argv[2] if len(sys.argv) > 2 else src + "_xv"
    D = json.loads((OUT_DIR / f"{src}.json").read_text())
    base = D["venue"]
    ids = listings()
    bars = {v: (Bars() if v == "binance" else VenueBars(v)) for v in ALL}
    n = 0
    for d in D["days"]:
        for t in d["tokens"]:
            ts, c = int(t["spike_ts"]), t["coin"]
            frames, listed, unavailable = {}, [], []
            for v in ALL:
                sym = ids[v].get(c)
                if not sym:
                    continue
                if v != base:
                    listed.append(v)
                f = bars[v].get(sym, ts - 45*MIN, ts + 6*MIN)
                if f.empty or ts - 11*MIN not in set(f.ts.astype(np.int64)):
                    if v != base:
                        unavailable.append(v)
                    continue
                frames[v] = f[COLS]
            views = {v: venue_view(f, ts, v) for v, f in frames.items()}
            views = {v: x for v, x in views.items() if x}
            bf = frames.get(base)
            move = None
            if bf is not None:
                w = bf[(bf.ts == ts - 11*MIN) | (bf.ts == ts)]
                if len(w) == 2 and w.close.iloc[0] > 0:
                    move = float(w.close.iloc[-1]/w.close.iloc[0] - 1)
            ons = {v: onset(f, ts, move, ts - 11*MIN) for v, f in frames.items()}
            got = {v: o for v, o in ons.items() if o is not None}
            leader, lead_min = None, 0
            if got and move and abs(move) >= 0.01:
                first_ts = min(got.values())
                first = sorted(v for v, o in got.items() if o == first_ts)
                bo = got.get(base)
                if bo == first_ts:
                    leader = "same minute" if len(first) > 1 else base
                else:
                    leader = first[0] if len(first) == 1 else "+".join(first)
                    lead_min = int((bo - first_ts)//MIN) if bo is not None else 0
            elif move is not None and abs(move) < 0.01:
                leader = "no clear move"
            tot = sum(x["qv"] for x in views.values())
            t["xv"] = {"base": base, "listed": listed, "unavailable": unavailable,
                       "spiked_on": [v for v, x in views.items() if v != base and x["spiked"]],
                       "reacted_on": [v for v, x in views.items() if v != base and x["reacted"]],
                       "leader": leader, "lead_min": lead_min,
                       "share": (views[base]["qv"]/tot) if base in views and tot > 0 else None,
                       "binance_share": (views[base]["qv"]/tot) if base in views and tot > 0 else None,
                       "move": move}
            n += 1
        print(f"  {d['date']} done", flush=True) if n % 200 < len(d["tokens"]) else None
    (OUT_DIR / f"{dst}.json").write_text(json.dumps(D))
    rows = [t["xv"] for d in D["days"] for t in d["tokens"]]
    from collections import Counter
    print(f"{n} rows -> {dst}.json | also spiked elsewhere "
          f"{np.mean([bool(r['spiked_on']) for r in rows]):.0%} | who moved first "
          f"{Counter(r['leader'] for r in rows).most_common(4)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
