"""Live features must equal the training features. Run: python -m live.test_featurize"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from vss import klines                                         # noqa: E402
from vss.config import OUT_DIR                                 # noqa: E402
from live import featurize                                     # noqa: E402
from predict5 import FEATS                                     # noqa: E402

P = pd.read_csv(OUT_DIR / "prespike50.csv").sort_values("ts").reset_index(drop=True)
P["am"] = P.s_cl.abs()
from live.model import training_rows
P["sofar"] = P.set_index(["symbol", "ts"]).index.map(
    training_rows().set_index(["symbol", "ts"]).sofar)
cnt = P.groupby("ts").size()
P["same_min"] = P.ts.map(cnt).astype(float)
tsv = P.ts.to_numpy()
P["same_5min"] = (np.searchsorted(tsv, tsv, side="right")
                  - np.searchsorted(tsv, tsv - 300_000, side="left")).astype(float)
S = P.dropna(subset=["ret_30d"]).sample(300, random_state=1)
cols = FEATS + ["same_min", "same_5min"]
worst = {c: 0.0 for c in cols}
bad_rows = {c: 0 for c in cols}
cache = {}
pool_ts, pool_sym = P.ts.to_numpy(), P.symbol.to_numpy()
for _, r in S.iterrows():
    # load only the 31 days this spike needs; whole histories blew the memory
    if r.symbol not in cache:
        import pyarrow.parquet as pq
        cache[r.symbol] = int(pq.read_table(klines.store_path("um", r.symbol),
                                            columns=["ts"]).column("ts")[0].as_py())
    w = klines.load("um", r.symbol,
                    start=pd.Timestamp(r.ts - (31*1440 + 10)*60_000, unit="ms", tz="UTC"),
                    end=pd.Timestamp(r.ts, unit="ms", tz="UTC"))
    f = featurize.per_symbol(w, len(w)-1, cache[r.symbol], bool(r.has_spot))
    if f is None:
        continue
    prev = P[(P.symbol == r.symbol) & (P.ts < r.ts)]
    f.update(featurize.market(int(r.ts), pool_ts, r.symbol, pool_sym,
                              int(prev.ts.iloc[-1]) if len(prev) else None))
    for c in cols:
        a, b = f.get(c, np.nan), r[c]
        if (a != a) and (b != b):
            continue
        diff = abs(a - b)/max(abs(b), 1e-9) if (a == a and b == b) else np.inf
        worst[c] = max(worst[c], diff)
        bad_rows[c] += diff > 1e-6
print(f"{len(S)} spikes compared")
for c in cols:
    flag = "OK " if bad_rows[c] == 0 else "DIFF"
    print(f"  {flag} {c:<16} rows differing: {bad_rows[c]:>3}  worst relative diff {worst[c]:.2e}")
