#!/usr/bin/env python3
"""
What the first minutes AFTER a spike say about the peak still to come.

    python confirm.py

Every factor tested so far was measured before the spike. But the peak arrives a
median of eight hours later, so the next 5-60 minutes are known long before it.
For each wait k, entry moves to the mid of bar spike+k+1 and the peak, the
+5%-before--5% outcome and the -5% touch are measured from THAT price over the
following 24 hours -- so whatever already happened in the waiting minutes earns
nothing, and nothing in the window leaks into its own outcome.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from vss import klines                                         # noqa: E402
from vss.config import OUT_DIR                                 # noqa: E402

WAITS = [0, 5, 15, 30, 60]
H = 1440


def main() -> int:
    F = pd.read_csv(OUT_DIR / "prespike.csv")
    out = []
    for n_, (sym, g) in enumerate(F.groupby("symbol"), 1):
        d = klines.load("um", sym)
        if d.empty:
            continue
        ts = d.ts.to_numpy()
        hi, lo, cl, op = (d[c].to_numpy(float) for c in ("high", "low", "close", "open"))
        qv, tb, tr = (d[c].to_numpy(float) for c in ("quote_volume", "taker_buy_quote", "trades"))
        cq = np.concatenate([[0], np.cumsum(qv)])
        cb = np.concatenate([[0], np.cumsum(tb)])
        ct = np.concatenate([[0], np.cumsum(tr)])
        n = len(ts)
        for r in g.itertuples():
            i = int(np.searchsorted(ts, r.ts))
            if i >= n or ts[i] != r.ts or i < 60:
                continue
            base_rate = (cq[i] - cq[i-60])/60            # $/min, prior hour
            e0 = (hi[i+1] + lo[i+1])/2 if i+1 < n else np.nan
            row = {"ts": r.ts, "symbol": sym, "date": r.date, "qv": r.qv,
                   "vol60": r.vol60, "r1": r.r1, "s_rng": r.s_rng,
                   "abs_s_cl": abs(r.s_cl), "has_spot": r.has_spot,
                   "trade_usd_spike": r.trade_usd_spike}
            for k in WAITS:
                e = i + k + 1                            # entry bar
                m0 = e + 1
                if m0 + 60 >= n:
                    break
                en = (hi[e] + lo[e])/2
                j = min(m0 + H, n)
                sh, sl = hi[m0:j]/en, lo[m0:j]/en
                pk = int(np.argmax(sh))
                row[f"peak_{k}"] = sh.max() - 1
                row[f"down_{k}"] = float((sl.min() - 1) <= -0.05)
                row[f"first_{k}"] = float(sh.max() - 1 >= 0.05 and sl[:pk+1].min() - 1 > -0.05)
                row[f"big_{k}"] = float(sh.max() - 1 >= 0.20)
                if k == 0:
                    continue
                a_, b_ = i + 1, i + k + 1                # the k minutes after the spike
                wq = cq[b_] - cq[a_]
                row[f"vol_keep_{k}"] = wq/qv[i] if qv[i] > 0 else np.nan
                row[f"vol_rate_{k}"] = (wq/k)/base_rate if base_rate > 0 else np.nan
                row[f"buy_{k}"] = (cb[b_] - cb[a_])/wq if wq > 0 else np.nan
                row[f"trades_{k}"] = ((ct[b_] - ct[a_])/k)/max((ct[i] - ct[i-60])/60, 1e-9)
                row[f"ret_{k}"] = cl[i+k]/e0 - 1
                row[f"hold_{k}"] = cl[i+k]/cl[i] - 1        # vs the spike close
                row[f"above_spike_hi_{k}"] = float(hi[i+1:i+k+1].max() > hi[i])
                row[f"dd_{k}"] = lo[i+1:i+k+1].min()/e0 - 1
                row[f"run_{k}"] = hi[i+1:i+k+1].max()/e0 - 1
            out.append(row)
        if n_ % 100 == 0:
            print(f"  {n_} symbols, {len(out):,} spikes", flush=True)
    C = pd.DataFrame(out)
    C.to_csv(OUT_DIR / "confirm.csv", index=False)
    print(f"wrote confirm.csv {C.shape}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
