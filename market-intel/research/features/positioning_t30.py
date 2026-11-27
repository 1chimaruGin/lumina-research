#!/usr/bin/env python3
"""
§4.28 Positioning after the spike (OI, long/short ratios, taker) at t = 30 min, walk-forward by month.

    python research/features/positioning_t30.py

Reuses the price-at-t features and forward return of §4.27c (out/whale_t30_rows.parquet is NOT required;
rows are rebuilt from §4.19 + bars). Metrics stamps: baseline <= ts - 5 min, last usable <= ts + 25 min.
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))

import json

import numpy as np
import pandas as pd
from scipy.stats import spearmanr

from live.common import MIN
from vss import klines
from vss.config import DATA_DIR, OUT_DIR
from whale_crowd_t30 import wf, PRICE, DAY

M5 = 5*MIN
POS = ["d_oi", "d_oi_usd", "d_top_pos", "d_top_acct", "d_global_acct", "taker_post", "oi_usd0"]


def build() -> pd.DataFrame:
    f = OUT_DIR / "positioning_t30_rows.parquet"
    if f.exists():
        return pd.read_parquet(f)
    R = pd.read_parquet(OUT_DIR / "direction_rows.parquet", columns=["symbol", "ts", "month", "lres"])
    R = R[R.lres.notna() & (R.month >= "2024-11") & (R.month <= "2026-09")]
    out = []
    for sym, g in R.groupby("symbol"):
        mf = DATA_DIR / "metrics" / "um" / f"{sym}-metrics.parquet"
        if not mf.exists():
            continue
        Mx = pd.read_parquet(mf).sort_values("ts"); mt = Mx.ts.to_numpy()
        d = klines.load("um", sym)
        t = d.ts.to_numpy(); h = d.high.to_numpy(float); l = d.low.to_numpy(float); c = d.close.to_numpy(float)
        for r in g.itertuples():
            i = int(np.searchsorted(t, r.ts)); k = int(np.searchsorted(t, r.ts + 29*MIN)); e = int(np.searchsorted(t, r.ts + DAY - MIN))
            if e >= len(t) or t[i] != r.ts or t[k] != r.ts + 29*MIN or t[e] != r.ts + DAY - MIN:
                continue
            j0 = int(np.searchsorted(mt, r.ts - M5, side="right")) - 1
            j1 = int(np.searchsorted(mt, r.ts + 25*MIN, side="right")) - 1
            if j0 < 0 or j1 <= j0 or r.ts - M5 - mt[j0] > 2*M5 or r.ts + 25*MIN - mt[j1] > 2*M5:
                continue
            a, b = Mx.iloc[j0], Mx.iloc[j1]
            post = Mx.iloc[j0+1:j1+1]
            lg = lambda x, y: float(np.log(y/x)) if x > 0 and y > 0 else np.nan
            ref = c[i]
            out.append({"symbol": sym, "ts": r.ts, "month": r.month,
                        "ret_t": c[k]/ref - 1, "max_t": h[i+1:k+1].max()/ref - 1, "min_t": l[i+1:k+1].min()/ref - 1,
                        "vol_t": float(np.std(np.diff(np.log(c[i:k+1])))), "fwd": c[e]/c[k] - 1,
                        "d_oi": lg(a.oi, b.oi), "d_oi_usd": lg(a.oi_usd, b.oi_usd),
                        "d_top_pos": lg(a.top_pos_ratio, b.top_pos_ratio), "d_top_acct": lg(a.top_acct_ratio, b.top_acct_ratio),
                        "d_global_acct": lg(a.global_acct_ratio, b.global_acct_ratio),
                        "taker_post": float(post.taker_ratio.mean()), "oi_usd0": float(np.log1p(a.oi_usd))})
    D = pd.DataFrame(out).sort_values("ts").reset_index(drop=True)
    D.to_parquet(f, index=False)
    return D


def main() -> int:
    D = build()
    print(f"{len(D):,} spikes with metrics ({D.month.min()} -> {D.month.max()})", flush=True)
    p0, p1, pp = wf(D, PRICE), wf(D, PRICE + POS), wf(D, POS)
    m = ~np.isnan(p0); y = D.fwd.to_numpy()[m]; g = (D.ts.to_numpy() // DAY)[m]
    r = {k: spearmanr(p[m], y).correlation for k, p in (("price", p0), ("price+pos", p1), ("pos", pp))}
    rng = np.random.default_rng(0); days = np.unique(g); idx = {d: np.flatnonzero(g == d) for d in days}; diffs = []; comb = []
    for _ in range(2000):
        s = np.concatenate([idx[d] for d in rng.choice(days, len(days))])
        a = spearmanr(p1[m][s], y[s]).correlation; b = spearmanr(p0[m][s], y[s]).correlation
        diffs.append(a - b); comb.append(a)
    lo, hi = np.percentile(diffs, [2.5, 97.5]); clo = np.percentile(comb, 2.5)
    print(f"OOF rows {int(m.sum()):,}: Spearman price {r['price']:+.3f}   price+positioning {r['price+pos']:+.3f}   positioning-only {r['pos']:+.3f}")
    print(f"delta {r['price+pos'] - r['price']:+.3f} [{lo:+.3f}, {hi:+.3f}];  combined lower bound {clo:+.3f}")
    passed = bool(r["price+pos"] - r["price"] >= 0.03 and lo > 0 and clo > 0)
    print("VERDICT:", "PASS (gate)" if passed else "FAIL")
    for k in POS:
        q = pd.qcut(D[k].rank(method="first"), 5, labels=False)
        print(f"  {k:<14} fwd by quintile: " + " ".join(f"{D.fwd[q == i].mean()*100:+.2f}%" for i in range(5)))
    json.dump({"rows": int(m.sum()), **{f"rho_{k}": v for k, v in r.items()}, "delta_lo": lo, "pass": passed},
              open(OUT_DIR / "positioning_t30.json", "w"), indent=1, default=float)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
