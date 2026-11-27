#!/usr/bin/env python3
"""
Prove the score is decided at the spike, by trying to make it cheat.

    python verify_at_spike.py --n 60

Reading the code is not proof.  This computes every sampled spike's features
TWICE from the same bar store:

  truncated   bars end AT the spike minute -- what a live scorer can see
  extended    the same bars plus 6 HOURS of future candles appended, with the
              spike still pointed at by index i

If any feature reaches past index i, the two differ.  The same is done for the
pool features (sofar / mkt60 / same_min / same_5min / n_today): once with only
the spikes that had happened, once with the whole period's spikes.  Then both
feature sets are pushed through that month's real model, so the check ends on
the number that actually matters -- the score.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from live import featurize                                    # noqa: E402
from live.common import MIN, Bars                             # noqa: E402
from live.model import MODELS                                 # noqa: E402
from vss.config import DATA_DIR, OUT_DIR                      # noqa: E402

FUTURE_MIN = 360            # how far past the spike the "extended" view sees

_models: dict = {}


def model_for(ts):
    import joblib
    m = pd.Timestamp(ts, unit="ms").strftime("%Y-%m")
    if m not in _models:
        _models[m] = joblib.load(MODELS / f"model_{m}.joblib")
    return _models[m]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=60)
    a = ap.parse_args()

    D = json.loads((OUT_DIR / "binance_2m_reg.json").read_text())
    rows = [t for d in D["days"] for t in d["tokens"] if "score_pred" in t]
    rng = np.random.default_rng(0)
    sample = [rows[i] for i in rng.choice(len(rows), min(a.n, len(rows)), replace=False)]

    bars = Bars()
    spot = {p.name[:-len("-1m.parquet")]
            for p in (DATA_DIR / "klines/spot").glob("*-1m.parquet")}
    all_ts = np.array(sorted(int(t["spike_ts"]) for t in rows), dtype=np.int64)
    all_sym = np.array([t["symbol"] for t in sorted(rows, key=lambda x: int(x["spike_ts"]))],
                       dtype=object)

    checked = feat_diff = score_diff = pool_diff = skipped = 0
    worst = 0.0
    for t in sample:
        ts, sym = int(t["spike_ts"]), t["symbol"]
        lo = ts - (31 * 1440 + 15) * MIN
        d_tr = bars.get(sym, lo, ts)
        d_ex = bars.get(sym, lo, ts + FUTURE_MIN * MIN)
        if d_tr.empty or int(d_tr.ts.iloc[-1]) != ts or len(d_ex) <= len(d_tr):
            skipped += 1
            continue
        i = int(np.searchsorted(d_ex.ts.to_numpy(), ts))
        assert int(d_ex.ts.iloc[i]) == ts, "spike row not found in extended frame"
        first = bars.store_bounds(sym)[0] or int(d_tr.ts.iloc[0])
        has_spot = f"{sym.replace('USDT', '')}USDT" in spot
        f_tr = featurize.per_symbol(d_tr, len(d_tr) - 1, first, has_spot)
        f_ex = featurize.per_symbol(d_ex, i, first, has_spot)
        if f_tr is None or f_ex is None:
            skipped += 1
            continue

        # pool features: only spikes that had already happened, vs all of them
        past = all_ts <= ts
        prev = all_ts[(all_sym == sym) & (all_ts < ts)]
        last = int(prev[-1]) if len(prev) else None
        m_tr = featurize.market(ts, all_ts[past], sym, all_sym[past], last)
        m_ex = featurize.market(ts, all_ts, sym, all_sym, last)
        if m_tr != m_ex:
            pool_diff += 1
            print(f"  POOL DIFFERS {sym} {ts}: "
                  f"{[(k, m_tr[k], m_ex[k]) for k in m_tr if m_tr[k] != m_ex[k]]}")

        bad = [k for k in f_tr
               if not (np.isnan(f_tr[k]) and np.isnan(f_ex[k])) and f_tr[k] != f_ex[k]]
        if bad:
            feat_diff += 1
            print(f"  FEATURE DIFFERS {sym} {ts}: "
                  f"{[(k, f_tr[k], f_ex[k]) for k in bad][:4]}")

        f_tr.update(m_tr)
        f_ex.update(m_ex)
        mdl = model_for(ts)
        s_tr, s_ex = (float(mdl["model"].predict_proba(
            pd.DataFrame([f])[mdl["features"]].astype(float))[:, 1][0])
            for f in (f_tr, f_ex))
        worst = max(worst, abs(s_tr - s_ex))
        if abs(s_tr - s_ex) > 1e-12:
            score_diff += 1
            print(f"  SCORE DIFFERS {sym} {ts}: {s_tr:.9f} vs {s_ex:.9f}")
        checked += 1

    print(f"\n  checked {checked} spikes (skipped {skipped} with no future bars stored)")
    print(f"  feature sets that changed when 6h of future bars were visible: {feat_diff}")
    print(f"  pool features that changed when future spikes were visible:    {pool_diff}")
    print(f"  scores that changed:                                           {score_diff}")
    print(f"  largest score difference seen: {worst:.2e}")
    ok = checked and not (feat_diff or pool_diff or score_diff)
    print("\n  VERDICT: " + ("decided at the spike — future bars change nothing"
                             if ok else "SOMETHING READS AHEAD, see above"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
