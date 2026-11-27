#!/usr/bin/env python3
"""Extend the open-interest / positioning store to today."""
from __future__ import annotations
import asyncio, sys
from datetime import date, timedelta
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from vss import metrics                                       # noqa: E402

syms = metrics.stored_symbols("um")
start = date.today() - timedelta(days=45)
end = date.today() - timedelta(days=1)
print(f"{len(syms)} symbols | {start} .. {end}", flush=True)
res = asyncio.run(metrics.download_many("um", syms, start, end,
                                        concurrency=12))
ok = sum(1 for v in res.values() if v > 0)
print(f"{ok}/{len(syms)} symbols updated")
