#!/usr/bin/env python3
"""
Extend the perp and spot stores to today, for a genuine forward test.

    python update_data.py

Every accuracy figure so far is walk-forward inside a fixed history: the model
never saw the test quarter, but I chose the model, the features and the universe
while looking at that same history. Six weeks have now elapsed since the dataset
was built, which is data nobody has looked at — the only kind that can actually
falsify the result.

Downloads both markets up to yesterday and reports how many NEW days each store
gained, so the size of the forward sample is explicit rather than assumed.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from vss import klines                                        # noqa: E402

logging.basicConfig(level=logging.WARNING, format="%(message)s")


def latest(market: str, syms: list[str], n: int = 25):
    out = []
    for s in syms[:n]:
        try:
            d = klines.load(market, s)
            if len(d):
                out.append(int(d["ts"].iloc[-1]))
        except Exception:                                      # noqa: BLE001
            pass
    return pd.to_datetime(max(out), unit="ms", utc=True) if out else None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--start", default=None)
    ap.add_argument("--end", default=str(date.today() - timedelta(days=1)))
    ap.add_argument("--concurrency", type=int, default=16)
    ap.add_argument("--market", default="both", choices=["um", "spot", "both"])
    a = ap.parse_args()

    markets = ["um", "spot"] if a.market == "both" else [a.market]
    for m in markets:
        syms = klines.stored_symbols(m)
        before = latest(m, syms)
        start = (a.start or
                 str((before - pd.Timedelta(days=3)).date()) if before
                 else "2026-07-01")
        print(f"\n{m}: {len(syms)} symbols | store ends "
              f"{before.date() if before is not None else '?'}")
        print(f"  downloading {start} .. {a.end}", flush=True)
        res = asyncio.run(klines.download_many(
            m, syms, date.fromisoformat(start), date.fromisoformat(a.end),
            concurrency=a.concurrency))
        after = latest(m, syms)
        ok = sum(1 for v in res.values() if v > 0)
        gained = ((after - before).days if before is not None
                  and after is not None else None)
        print(f"  {ok}/{len(syms)} symbols updated | store now ends "
              f"{after.date() if after is not None else '?'}"
              f"{f' (+{gained} days)' if gained is not None else ''}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
