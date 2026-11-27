#!/usr/bin/env python3
"""
Agent harness, step 1: the full minute-by-minute path of every pool spike.

    python research/agent/build_paths.py

Pool = every Binance spike the scorer rates >= 0.85 (within-period percentile
on the 24-month set; the live system's pct_live is the same idea). For each,
the 1-minute path from 30 minutes BEFORE the spike to 7 DAYS after, relative
to the spike bar's close, plus the entry mid of the bar after the spike and
the spike's own features. Any entry or exit rule can then be scored exactly
on arrays, walk-forward, at equal exposure -- no re-reading klines per test.

Output: out/agent_paths.npz (arrays) + out/agent_pool.parquet (one row per spike).
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import numpy as np
import pandas as pd

from live.common import MIN
from predict5 import FEATS
from vss import klines
from vss.config import OUT_DIR

PRE, POST = 30, 7*1440                 # bars before the spike, bars after
POOL_PCT = 0.85


def build(P: pd.DataFrame, market: str = "um"):
    """Minute paths for the spikes in P (needs symbol, ts). Returns (O, H, L, C, V, P_kept) with
    P_kept carrying entry_rel = mid of the bar after the spike, relative to the spike close."""
    P = P.sort_values("ts").reset_index(drop=True)
    n = PRE + 1 + POST
    O = np.full((len(P), n), np.nan, np.float32); H = O.copy(); L = O.copy(); C = O.copy(); V = O.copy()
    entry = np.full(len(P), np.nan); keep = np.zeros(len(P), bool)
    for sym, g in P.groupby("symbol"):
        d = klines.load(market, sym)
        if d is None or d.empty:
            continue
        t = d.ts.to_numpy(); o = d.open.to_numpy(float); h = d.high.to_numpy(float)
        l = d.low.to_numpy(float); c = d.close.to_numpy(float)
        v = (d.quote_volume if "quote_volume" in d else d.volume).to_numpy(float)
        for idx, ts in zip(g.index, g.ts):
            i = int(np.searchsorted(t, ts))
            if i >= len(t) or t[i] != ts or i + 1 >= len(t) or t[i+1] != ts + MIN:
                continue
            ref = c[i]                               # spike bar close = 0%
            if not np.isfinite(ref) or ref <= 0:
                continue
            a, b = i - PRE, i + 1 + POST
            src0, dst0 = max(a, 0), max(0, -a)
            src1 = min(b, len(t)); k = src1 - src0
            # require a contiguous minute grid; interior gaps break index arithmetic
            if k < PRE + 1 + 1440 or t[src1-1] - t[src0] != (k-1)*MIN:
                continue
            sl = slice(dst0, dst0 + k)
            O[idx, sl] = o[src0:src1]/ref - 1; H[idx, sl] = h[src0:src1]/ref - 1
            L[idx, sl] = l[src0:src1]/ref - 1; C[idx, sl] = c[src0:src1]/ref - 1
            V[idx, sl] = v[src0:src1]/max(v[i], 1e-9)          # volume relative to the spike bar
            entry[idx] = (h[i+1] + l[i+1])/2/ref - 1              # mid of the bar after the spike
            keep[idx] = True
    P = P.copy(); P["entry_rel"] = entry; P = P[keep].reset_index(drop=True)
    O, H, L, C, V = (x[keep] for x in (O, H, L, C, V))
    return O, H, L, C, V, P


def main() -> int:
    S = pd.read_parquet(OUT_DIR / "backfill_scored.parquet")
    S = S[S.score.notna()].copy()
    S["pct_period"] = S.groupby("month").score.rank(pct=True)
    P = S[S.pct_period >= POOL_PCT].sort_values("ts").reset_index(drop=True)
    print(f"pool >= {POOL_PCT}: {len(P):,} spikes, {P.month.min()}..{P.month.max()}, "
          f"{len(P)/((P.ts.max()-P.ts.min())/86_400_000):.1f}/day")
    O, H, L, C, V, P = build(P, "um")
    np.savez_compressed(OUT_DIR / "agent_paths.npz", O=O, H=H, L=L, C=C, V=V, pre=PRE, post=POST)
    P[["symbol", "ts", "month", "pct_period", "score", "entry_rel", "res10", "res15", "max_gain", "min_draw", "end_ret"] + FEATS].to_parquet(OUT_DIR / "agent_pool.parquet")
    print(f"kept {len(P):,} with a complete 24h+ path ({(~np.isnan(C[:, -1])).mean()*100:.0f}% have the full 7 days); "
          f"arrays {O.nbytes*5/1e6:.0f} MB")
    print(f"entry vs spike close: median {np.nanmedian(P.entry_rel)*100:+.2f}%  p10 {np.nanpercentile(P.entry_rel,10)*100:+.2f}%  p90 {np.nanpercentile(P.entry_rel,90)*100:+.2f}%")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
