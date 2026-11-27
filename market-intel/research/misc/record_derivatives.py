#!/usr/bin/env python3
"""
Record open interest, funding, positioning and liquidations. Run it and leave it.

    python record_derivatives.py                       # universe symbols
    python record_derivatives.py --symbols BLESSUSDT,SKYAIUSDT
    python record_derivatives.py --book                # also top-of-book
    python record_derivatives.py --backfill-funding    # one-shot, then exits

Start this TODAY even if the analysis is not ready. Binance serves only the last
30 days of open interest and positioning history, and liquidations are never
served at all — a day not recorded is a day gone permanently. Funding is the one
exception and can be backfilled at any time (`--backfill-funding`).

Output: data/derivatives/<stream>/<YYYY-MM-DD>.jsonl (append-only, crash-safe).

Rate limits are handled off Binance's own `X-MBX-USED-WEIGHT-1M` header rather
than a local guess, `/futures/data/*` is treated as the separate stricter bucket
it is, and everything available over websocket (funding, liquidations, book) is
taken that way so it costs no REST budget at all.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from vss import klines, universe                        # noqa: E402
from vss.recorder import (REC_DIR, DerivativesRecorder,  # noqa: E402
                          backfill_funding)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--market", default="um", choices=["um"])
    ap.add_argument("--symbols", help="comma separated; default = saved universe")
    ap.add_argument("--limit-symbols", type=int)
    ap.add_argument("--oi-interval", type=float, default=60.0,
                    help="seconds between open-interest sweeps")
    ap.add_argument("--ratio-interval", type=float, default=900.0,
                    help="seconds between positioning sweeps")
    ap.add_argument("--book", action="store_true",
                    help="also record top-of-book spread and imbalance")
    ap.add_argument("--backfill-funding", action="store_true",
                    help="fetch full funding history, then exit")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)-14s %(message)s",
        datefmt="%H:%M:%S", stream=sys.stdout,
    )

    if args.symbols:
        syms = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    else:
        syms = universe.load(args.market) or klines.stored_symbols(args.market)
    if not syms:
        sys.exit("no symbols — run: python vss.py universe")
    if args.limit_symbols:
        syms = syms[: args.limit_symbols]

    if args.backfill_funding:
        n = asyncio.run(backfill_funding(syms, args.market))
        print(f"\n{n:,} funding rows -> {REC_DIR / 'funding_hist'}")
        return 0

    # sanity-check the weight budget before starting
    weight_per_min = len(syms) * 60 / args.oi_interval
    if weight_per_min > 1500:
        print(f"⚠️  {len(syms)} symbols every {args.oi_interval:.0f}s = "
              f"{weight_per_min:.0f} weight/min, too close to the 2400 limit.\n"
              f"    raise --oi-interval to "
              f"{len(syms) * 60 / 1200:.0f}s or cut the symbol list.")
        return 1

    rec = DerivativesRecorder(syms, args.market,
                              oi_interval=args.oi_interval,
                              ratio_interval=args.ratio_interval)
    try:
        asyncio.run(rec.run(book=args.book))
    except KeyboardInterrupt:
        print("\nstopped — data is on disk")
    return 0


if __name__ == "__main__":
    sys.exit(main())
