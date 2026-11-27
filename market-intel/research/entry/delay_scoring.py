#!/usr/bin/env python3
"""
Is a super-pump best predicted AT the spike, or 5-120 minutes after it?

    python research/entry/delay_scoring.py

Waiting costs basis and buys information. Which wins is an empirical question
and the honest test has to charge BOTH sides:

  cost        entry moves to the price D minutes later, so any move already
              made is gone
  benefit     the first D minutes of the post-spike path become features --
              did volume sustain, did price hold its gain, did it make a new
              high, how violent was the chop

Previous work here is not decisive. "Entry is now" was measured on peak-touch,
not on a tradeable bracket, and the iron law about entering late came from BSC
memecoin copying where moves resolve in seconds. These spikes take a median
12.6h to top out, so 30 minutes is 4% of the move, not all of it.

Judged on the configuration actually chosen: +15% target, -15% stop, 7-day
window, first-touch, ties to the stop, 10bps round trip. The model is retrained
walk-forward at every delay, so each delay is scored by its own model and no
delay borrows another's ranking.
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import warnings
import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor

from improve_models import wilson
from live.common import MIN
from rank_harness import FIRST_TEST, GB
from rank_live import LIVE
from vss import klines
from vss.config import OUT_DIR

warnings.filterwarnings("ignore")
DELAYS = [0, 5, 15, 30, 60, 120]
TGT, STOP, COST = 0.15, -0.15, 0.0010
SPAN = 1440*7


def path_feats(hi, lo, cl, vol, en0) -> dict:
    """What the post-spike minutes reveal. All relative to the SPIKE bar, so a
    delayed entry does not smuggle in its own price as information."""
    if len(cl) == 0:
        return {}
    r = cl/en0 - 1
    up = int((np.diff(cl) > 0).sum()) if len(cl) > 1 else 0
    return {
        "d_ret": float(r[-1]),
        "d_max": float(hi.max()/en0 - 1),
        "d_min": float(lo.min()/en0 - 1),
        "d_hold": float(r[-1]/(hi.max()/en0 - 1)) if hi.max()/en0 - 1 > 1e-9 else 0.0,
        "d_upfrac": up/max(len(cl) - 1, 1),
        "d_vol": float(np.log1p(vol.sum())),
        "d_voldecay": float(vol[-max(len(vol)//3, 1):].mean()/(vol[:max(len(vol)//3, 1)].mean() + 1e-9)),
        "d_rng": float((hi.max() - lo.min())/en0),
        "d_std": float(np.std(r)) if len(r) > 2 else 0.0,
        "d_newhi": float(np.argmax(hi)/max(len(hi) - 1, 1)),
    }


def main() -> int:
    P = pd.read_csv(OUT_DIR / "prespike50.csv")
    P["am"] = P.s_cl.abs()
    P["month"] = pd.to_datetime(P.ts, unit="ms").dt.strftime("%Y-%m")
    base = [f for f in LIVE if f in P.columns]
    rows = []
    syms = sorted(P.symbol.unique())
    for n, s in enumerate(syms, 1):
        g = P[P.symbol == s]
        try:
            d = klines.load("um", s)
        except Exception:                                       # noqa: BLE001
            continue
        if d is None or d.empty:
            continue
        t = d.ts.to_numpy(); H = d.high.to_numpy(float)
        L = d.low.to_numpy(float); C = d.close.to_numpy(float); V = d.volume.to_numpy(float)
        for row in g.itertuples():
            ts = int(row.ts)
            i = int(np.searchsorted(t, ts)); e = i + 1
            if i >= len(t) or t[i] != ts or e >= len(t) or t[e] != ts + MIN:
                continue
            en0 = (H[e] + L[e])/2
            if not np.isfinite(en0) or en0 <= 0:
                continue
            end = min(e + 1 + SPAN, len(t),
                      int(np.searchsorted(t, ts + 2*MIN + SPAN*MIN)))
            if end - (e + 1) < SPAN - SPAN//40:
                continue
            for D in DELAYS:
                m = e + 1 + D                      # entry bar for this delay
                if m >= end - 60:
                    continue
                enD = (H[m] + L[m])/2
                if not np.isfinite(enD) or enD <= 0:
                    continue
                hi, lo, cl = H[m+1:end], L[m+1:end], C[m+1:end]
                if len(cl) < 60:
                    continue
                up = np.flatnonzero(hi/enD - 1 >= TGT)
                dn = np.flatnonzero(lo/enD - 1 <= STOP)
                fu = int(up[0]) if len(up) else None
                fd = int(dn[0]) if len(dn) else None
                ret = STOP if (fd is not None and (fu is None or fd <= fu)) else (
                    TGT if fu is not None else float(cl[-1]/enD - 1))
                rec = {f: getattr(row, f, np.nan) for f in base}
                rec |= {"symbol": s, "ts": ts, "month": row.month, "D": D,
                        "ret": ret - COST,
                        "peak": max(float(row.max_gain), 0.0)}
                if D > 0:
                    rec |= path_feats(H[e+1:m+1], L[e+1:m+1], C[e+1:m+1], V[e+1:m+1], en0)
                rows.append(rec)
        if n % 150 == 0:
            print(f"  {n}/{len(syms)} symbols, {len(rows)} rows", flush=True)
    R = pd.DataFrame(rows)
    R.to_parquet(OUT_DIR / "delay_scoring.parquet")
    print(f"\n{len(R)} rows = {R.ts.nunique()} spikes x {R.D.nunique()} delays\n")

    pf = [c for c in R.columns if c.startswith("d_")]
    print("=== top slice by a model retrained at each delay, +15%/-15% over 7d ===")
    print(f"  {'delay':<8}{'n':>6}{'EV all':>9}{'EV top10%':>11}{'EV top5%':>10}"
          f"{'win% top5':>11}{'feats':>7}")
    out = {}
    for D in DELAYS:
        A = R[R.D == D].copy()
        if len(A) < 500:
            continue
        feats = base + (pf if D > 0 else [])
        feats = [f for f in feats if f in A.columns and A[f].notna().any()]
        s = pd.Series(np.nan, index=A.index, dtype=float)
        for m in sorted(x for x in A.month.unique() if x >= FIRST_TEST):
            tr, te = A.month < m, A.month == m
            if tr.sum() < 400 or not te.any():
                continue
            use = [f for f in feats if A.loc[tr, f].nunique(dropna=True) > 1]
            s[te] = HistGradientBoostingRegressor(
                loss="quantile", quantile=0.90, **GB).fit(
                A.loc[tr, use], np.log1p(A.loc[tr, "peak"])).predict(A.loc[te, use])
        A["s"] = s
        Dd = A.dropna(subset=["s"])
        if len(Dd) < 300:
            continue
        t10 = Dd[Dd.s >= Dd.s.quantile(0.90)]
        t5 = Dd[Dd.s >= Dd.s.quantile(0.95)]
        out[D] = (Dd.ret.mean(), t10.ret.mean(), t5.ret.mean(), len(t5))
        print(f"  +{D:<7}{len(Dd):>6}{Dd.ret.mean()*100:>8.2f}%{t10.ret.mean()*100:>10.2f}%"
              f"{t5.ret.mean()*100:>9.2f}%{(t5.ret > 0).mean()*100:>10.0f}%{len(feats):>7}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
