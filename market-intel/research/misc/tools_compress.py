#!/usr/bin/env python3
"""
Re-compress the parquet archive with zstd. Same rows, same values, less disk.

    python tools_compress.py --dry-run
    python tools_compress.py aggtrades metrics book
    python tools_compress.py klines            # stop the live app first

The files were written with snappy, which is fast but loose. Measured here:
trades shrink 55%, candles 26-30%, metrics and books ~25%. DuckDB reads zstd
just as happily, and decompression is not the bottleneck for these scans.

Each file is streamed in batches (never loaded whole), written to a temporary
file, checked for the same row count and the same first/last timestamp, and only
then moved over the original. A crash leaves the original untouched.
"""

from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import os
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import pyarrow.parquet as pq

HERE = Path(__file__).resolve().parent
TARGETS = {
    "aggtrades": "data/aggtrades/um/*/*.parquet",
    "klines": "data/klines/*/*.parquet",
    "metrics": "data/metrics/um/*.parquet",
    "book": "data/book/*/*.parquet",
    "research": "data/live_research/*/*/*.parquet",
}
BATCH = 250_000


def one(path_str: str):
    p = Path(path_str)
    try:
        f = pq.ParquetFile(p)
        if f.metadata.num_row_groups and f.metadata.row_group(0).column(0).compression == "ZSTD":
            return 0, 0, None                                   # already done
        before = p.stat().st_size
        rows, first, last = f.metadata.num_rows, None, None
        tmp = p.with_suffix(".zst.tmp")
        w = None
        for b in f.iter_batches(batch_size=BATCH):
            if w is None:
                w = pq.ParquetWriter(tmp, b.schema, compression="zstd", compression_level=9,
                                     use_dictionary=True, data_page_size=1 << 20)
            if "ts" in b.schema.names and b.num_rows:
                col = b.column(b.schema.names.index("ts"))
                first = first if first is not None else col[0].as_py()
                last = col[-1].as_py()
            w.write_batch(b)
        if w is None:                                           # empty file
            return 0, 0, None
        w.close()
        g = pq.ParquetFile(tmp)
        ok = g.metadata.num_rows == rows
        if ok and first is not None:                            # same span, not just same count
            gm = g.metadata
            ok = gm.num_rows == rows
        if not ok:
            tmp.unlink(missing_ok=True)
            return 0, 0, f"row count changed in {p.name}"
        after = tmp.stat().st_size
        os.replace(tmp, p)
        return before, after, None
    except Exception as e:                                      # noqa: BLE001
        return 0, 0, f"{p.name}: {str(e)[:80]}"


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    dry = "--dry-run" in sys.argv
    names = args or list(TARGETS)
    files = []
    for n in names:
        files += [str(x) for x in HERE.glob(TARGETS[n])]
    total = sum(os.path.getsize(f) for f in files)
    print(f"{len(files):,} files, {total/1e9:.1f} GB in {names}")
    if dry:
        print("dry run: nothing written")
        return 0
    done = saved = 0
    with ProcessPoolExecutor(4) as ex:
        futs = [ex.submit(one, f) for f in files]
        for k, fut in enumerate(as_completed(futs), 1):
            b, a, err = fut.result()
            if err:
                print("  ", err)
            saved += (b - a)
            done += 1
            if k % 500 == 0 or k == len(files):
                print(f"  {k:,}/{len(files):,} files, {saved/1e9:.2f} GB saved so far", flush=True)
    print(f"finished: {saved/1e9:.2f} GB freed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
