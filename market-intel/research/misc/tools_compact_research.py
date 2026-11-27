#!/usr/bin/env python3
"""
Merge the live app's 10-minute research parts into one file per exchange per day.

    python tools_compact_research.py [--keep-today]

The app writes data/live_research/<kind>/<date>/<venue>_<HHMMSS>.parquet every ten
minutes, which is right for a process that must not lose data on a crash and wrong
for reading: a month of it is thousands of small files. This merges each finished
day into <venue>.parquet and deletes the parts it consumed.
"""

from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent / "data" / "live_research"


def main() -> int:
    today = pd.Timestamp.utcnow().strftime("%Y-%m-%d")
    merged = 0
    for kind in sorted(p for p in ROOT.glob("*") if p.is_dir()):
        for day in sorted(p for p in kind.glob("*") if p.is_dir()):
            if day.name == today and "--keep-today" in sys.argv:
                continue
            for venue in sorted({f.name.rsplit("_", 1)[0] for f in day.glob("*_*.parquet")}):
                parts = sorted(day.glob(f"{venue}_*.parquet"))
                if not parts:
                    continue
                out = day / f"{venue}.parquet"
                frames = [pd.read_parquet(p) for p in parts]
                if out.exists():
                    frames.insert(0, pd.read_parquet(out))
                df = pd.concat(frames, ignore_index=True)
                if "ts" in df.columns:
                    df = df.sort_values("ts").reset_index(drop=True)
                tmp = out.with_suffix(".tmp")
                df.to_parquet(tmp, index=False)
                tmp.rename(out)                                # replace only once written
                for p in parts:
                    p.unlink()
                merged += len(parts)
                print(f"  {kind.name}/{day.name}/{venue}: {len(parts)} parts -> {len(df):,} rows")
    print(f"merged {merged} part files")
    return 0


if __name__ == "__main__":
    sys.exit(main())
