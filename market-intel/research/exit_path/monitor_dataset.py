#!/usr/bin/env python3
"""
Per-minute dataset for a LEARNED position monitor.

    python research/exit_path/monitor_dataset.py

Every exit test so far was a hand rule (124 of them, trailing stops, ladders,
breakeven) and every one lost to a fixed bracket. Nobody has asked the learned
question: standing at minute t of an OPEN position, reading the path so far,
what happens from here? This builds the rows for that question.

Spikes come from data/clm_gate (was clm/spikes/data_gate) (7.4k Binance spikes, causal features,
scorer percentile, bracket verdicts). For each spike and each checkpoint
t in T, if the position is still open under the +10/-5 bracket at minute t:

  path features (known at t)   ret_now, max/min so far, drawdown from the peak,
                               minutes since the peak, 5m/15m returns, share of
                               minutes above entry, volume now vs the spike bar
                               and vs the first five minutes, range so far
  forward labels (from t)      fwd_res10: win/stop/timeout of the +10/-5 race
                               from t on; fwd_max: highest high from t to the
                               end; fwd_max20: reaches +20% from entry after t;
                               end_ret: close at the window end; and the same
                               race for +15/-15

Entry, window and tie rules are bracket_eval.race's exactly: entry = mid of the
bar after the spike, 24h window, a same-bar touch of both levels is a stop.
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import numpy as np
import pandas as pd

from live.common import AFTER, MIN
from vss import klines

GATE = _pl.Path(__file__).resolve().parents[2] / "data/clm_gate"   # was ../clm/spikes/data_gate
OUT = _pl.Path(__file__).resolve().parents[2] / "out" / "monitor_rows.parquet"
T = (5, 15, 30, 60, 120, 240, 480)
BR = {"10": (0.10, -0.05), "15": (0.15, -0.15)}


def first_touch(hi, lo, up, dn, start=0):
    """index of the first bar >= start touching up / dn (None if never)."""
    u = np.flatnonzero(hi[start:] >= up); d = np.flatnonzero(lo[start:] <= dn)
    return (int(u[0]) + start if len(u) else None), (int(d[0]) + start if len(d) else None)


def verdict(fu, fd):
    if fd is not None and (fu is None or fd <= fu):
        return "stop"
    return "win" if fu is not None else "timeout"


def rows_for(sym: str, spikes: pd.DataFrame) -> list[dict]:
    try:
        d = klines.load("um", sym)
    except Exception:                                           # noqa: BLE001
        return []
    if d is None or d.empty:
        return []
    t = d.ts.to_numpy(); H = d.high.to_numpy(float); L = d.low.to_numpy(float)
    C = d.close.to_numpy(float)
    V = (d.quote_volume if "quote_volume" in d else d.volume).to_numpy(float)
    out = []
    for r in spikes.itertuples(index=False):
        ts = int(r.ts)
        i = int(np.searchsorted(t, ts))
        if i >= len(t) or t[i] != ts:
            continue
        e = i + 1
        if e >= len(t) or t[e] != ts + MIN:
            continue
        en = (H[e] + L[e])/2
        if not np.isfinite(en) or en <= 0:
            continue
        m0 = e + 1
        j = min(m0 + AFTER, len(t), int(np.searchsorted(t, ts + 2*MIN + AFTER*MIN)))
        if j - m0 < AFTER - 40:
            continue
        hi = H[m0:j]/en - 1; lo = L[m0:j]/en - 1; cl = C[m0:j]/en - 1; vol = V[m0:j]
        n = len(cl)
        cmax = np.maximum.accumulate(hi); cmin = np.minimum.accumulate(lo)
        touches = {k: first_touch(hi, lo, up, dn) for k, (up, dn) in BR.items()}
        spike_vol = V[i]; first5 = vol[:5].mean()
        for tt in T:
            if tt >= n:
                break
            k = tt - 1                              # last observed bar index
            open_ = {}
            for key, (fu, fd) in touches.items():
                open_[key] = (fu is None or fu >= tt) and (fd is None or fd >= tt)
            if not (open_["10"] or open_["15"]):
                continue
            peak_i = int(np.argmax(hi[:tt]))
            v5 = vol[max(0, tt-5):tt].mean()
            row = {"id": r.id, "symbol": sym, "ts": ts, "t": tt,
                   "open10": open_["10"], "open15": open_["15"],
                   # --- path so far ---
                   "ret_now": cl[k], "max_sf": cmax[k], "min_sf": cmin[k],
                   "dd_peak": (1 + cl[k])/(1 + cmax[k]) - 1, "min_since_peak": tt - 1 - peak_i,
                   "r5": cl[k] - (cl[k-5] if tt > 5 else 0.0), "r15": cl[k] - (cl[k-15] if tt > 15 else 0.0),
                   "above_share": float((cl[:tt] > 0).mean()), "rng_sf": cmax[k] - cmin[k],
                   "vol_vs_spike": v5/spike_vol if spike_vol > 0 else np.nan,
                   "vol_vs_first5": v5/first5 if first5 > 0 else np.nan,
                   "up_share15": float((np.diff(cl[max(0, tt-16):tt]) > 0).mean()) if tt > 1 else 0.5,
                   # --- forward, from t ---
                   "fwd_max": float(hi[tt:].max()), "fwd_min": float(lo[tt:].min()),
                   "fwd_max20": bool(hi[tt:].max() >= 0.20), "end_ret": float(cl[-1])}
            for key, (up, dn) in BR.items():
                fu, fd = first_touch(hi, lo, up, dn, start=tt)
                row[f"fwd_res{key}"] = verdict(fu, fd)
                row[f"fwd_when{key}"] = (min(x for x in (fu, fd) if x is not None) - tt
                                         if (fu is not None or fd is not None) else None)
            out.append(row)
        # spike-level timing facts (first touch minutes), once per spike
        out.append({"id": r.id, "symbol": sym, "ts": ts, "t": 0,
                    "fu10": touches["10"][0], "fd10": touches["10"][1],
                    "fu15": touches["15"][0], "fd15": touches["15"][1],
                    "peak_min": int(np.argmax(hi)), "peak": float(hi.max()), "end_ret": float(cl[-1])})
    return out


def main() -> int:
    meta = pd.read_parquet(GATE / "meta.parquet")
    print(f"{len(meta):,} spikes from the gate set; building checkpoints at t = {T}")
    rows = []
    for n, (sym, g) in enumerate(meta.groupby("symbol"), 1):
        rows += rows_for(sym, g)
        if n % 100 == 0:
            print(f"  {n} symbols, {len(rows):,} rows", flush=True)
    R = pd.DataFrame(rows)
    R = R.merge(meta[["id", "month", "band", "bench", "res", "win", "ev"]], on="id", how="left")
    R.to_parquet(OUT)
    S = R[R.t == 0]; P = R[R.t > 0]
    print(f"\nwrote {OUT}: {len(P):,} checkpoint rows over {P.id.nunique():,} spikes, "
          f"{len(S):,} spike-level rows")
    print("\nopen under +10/-5 at minute t (share of spikes) and forward win rate of those still open:")
    for tt in T:
        g = P[(P.t == tt) & P.open10]
        if len(g):
            print(f"  t={tt:>3}: open {len(g)/len(S)*100:5.1f}%   fwd win {(g.fwd_res10=='win').mean()*100:5.1f}%   "
                  f"fwd stop {(g.fwd_res10=='stop').mean()*100:5.1f}%   reaches +20% later {g.fwd_max20.mean()*100:4.1f}%")
    print("\nwhen stops and targets happen (minutes after entry, +10/-5):")
    for name, col in (("stop", "fd10"), ("target", "fu10")):
        v = S[col].dropna()
        print(f"  {name:<7} n={len(v):>5}  p25 {v.quantile(.25):>5.0f}  median {v.median():>5.0f}  p75 {v.quantile(.75):>5.0f}  "
              f"within 5m {(v<5).mean()*100:4.1f}%  within 30m {(v<30).mean()*100:4.1f}%  within 2h {(v<120).mean()*100:4.1f}%")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
