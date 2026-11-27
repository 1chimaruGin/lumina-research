#!/usr/bin/env python3
"""
Score a scanned exchange page with the monthly walk-forward models.

    python score_offline.py bybit_two_month_xv bybit_two_month_pred

Each spike is scored by the model for its own month, which was trained only on
earlier months. The model was trained on Binance, so scores on other exchanges
are marked untested: their candles carry no trade count or taker-buy volume, and
its accuracy there has never been measured.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from live import featurize                                     # noqa: E402
from live.common import MIN, Bars, VenueBars                   # noqa: E402
from live.engine import cutoff                                 # noqa: E402
from live.model import MODELS, build                           # noqa: E402
from vss.config import DATA_DIR, OUT_DIR                       # noqa: E402

_models: dict = {}


def model_for(ts):
    import joblib
    m = pd.Timestamp(ts, unit="ms").strftime("%Y-%m")
    if m not in _models:
        f = MODELS / f"model_{m}.joblib"
        if not f.exists():
            print(f"  building model for {m} ...", flush=True)
            build(m)
        _models[m] = joblib.load(f)
    return _models[m]


def main() -> int:
    src = sys.argv[1]
    dst = sys.argv[2] if len(sys.argv) > 2 else src + "_pred"
    D = json.loads((OUT_DIR / f"{src}.json").read_text())
    venue = D["venue"]
    bars = Bars() if venue == "binance" else VenueBars(venue)
    spot = {p.name[:-len("-1m.parquet")] for p in (DATA_DIR/"klines/spot").glob("*-1m.parquet")}
    rows = [(d, t) for d in D["days"] for t in d["tokens"]]
    pool_ts = np.array(sorted(int(t["spike_ts"]) for _, t in rows), dtype=np.int64)
    pool_sym = np.array([t["symbol"] for _, t in sorted(rows, key=lambda x: int(x[1]["spike_ts"]))],
                        dtype=object)
    cut, scored, calls, hits = cutoff(), 0, 0, 0
    for _, t in rows:
        ts, sym = int(t["spike_ts"]), t["symbol"]
        d = bars.get(sym, ts - (31*1440 + 15)*MIN, ts)
        f = None
        if not d.empty and int(d.ts.iloc[-1]) == ts:
            first = bars.store_bounds(sym)[0] or int(d.ts.iloc[0])
            f = featurize.per_symbol(d, len(d) - 1, first, f"{t['coin']}USDT" in spot)
        if f is None:
            t["pred"] = None
            continue
        prev = pool_ts[(pool_sym == sym) & (pool_ts < ts)]
        f.update(featurize.market(ts, pool_ts, sym, pool_sym,
                                  int(prev[-1]) if len(prev) else None))
        m = model_for(ts)
        sc = float(m["model"].predict_proba(pd.DataFrame([f])[m["features"]].astype(float))[:, 1][0])
        t["pred"] = {"score": sc, "call": int(sc >= cut), "untested": int(venue != "binance")}
        scored += 1
        if sc >= cut:
            calls += 1
            g, wp = t["stats"].get("max_gain"), t["stats"].get("worst_pre")
            hits += (g is not None and g > 0.05) and (wp is None or wp >= -0.05)
    D["untested"] = int(venue != "binance")
    (OUT_DIR / f"{dst}.json").write_text(json.dumps(D))
    print(f"{dst}.json: {len(rows)} rows, {scored} scored, {calls} calls at >= {cut:.2f}, {hits} hits")
    return 0


if __name__ == "__main__":
    sys.exit(main())
