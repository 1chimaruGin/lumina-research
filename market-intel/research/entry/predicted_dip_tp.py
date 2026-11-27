#!/usr/bin/env python3
"""
§4.26 Predicted dip entry + predicted take-profit + leverage (the user's design), judged walk-forward.

    python research/entry/predicted_dip_tp.py

Targets per spike over the 24 h after the entry bar, relative to the entry mid E: lo = lowest low, hi = highest
high. Quantile models (scorer params) walk-forward by month on ALL spikes (ts <= month start - 24 h). Each
pool-A spike then gets: limit buy at E(1+lo_q), take-profit at E(1+hi_q) touched after the fill bar, stop at
fill(1-s), s = max(5%, lo_q - lo_0.1) + 2%, leverage min(10, floor(0.8/s)). Kill criteria: RESEARCH.md §4.26.
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1] / "selection"))
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1] / "data"))

import json
import warnings

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor

from causal_pct import ALL
from live.common import MIN
from live.model import PARAMS
from side_free import paths, DEV0, HOLD1
from vss import klines
from vss.config import OUT_DIR

warnings.filterwarnings("ignore")
WIN, DAY, FEE, SLIP, FUND8H, MAINT = 1440, 86_400_000, 0.0008, 0.0010, 0.0001, 0.005
INPUTS = ALL + ["pct_m"]
QLO, QHI = (0.1, 0.3, 0.5, 0.7), (0.3, 0.5, 0.7)
DEV1 = pd.Timestamp("2026-10-01", tz="UTC")


def targets(R: pd.DataFrame) -> pd.DataFrame:
    f = OUT_DIR / "dip_tp_targets.parquet"
    if f.exists():
        return R.merge(pd.read_parquet(f), on=["symbol", "ts"], how="left")
    lo = np.full(len(R), np.nan); hi = lo.copy()
    for sym, g in R.groupby("symbol"):
        d = klines.load("um", sym)
        t = d.ts.to_numpy(); h = d.high.to_numpy(float); l = d.low.to_numpy(float)
        for idx, ts in zip(g.index, g.ts):
            i = int(np.searchsorted(t, ts)); j0 = i + 2
            if j0 + WIN > len(t) or t[i] != ts or t[i+1] != ts + MIN or t[j0+WIN-1] - t[j0] != (WIN-1)*MIN:
                continue
            e = (h[i+1] + l[i+1])/2
            lo[idx] = l[j0:j0+WIN].min()/e - 1; hi[idx] = h[j0:j0+WIN].max()/e - 1
    T = pd.DataFrame({"symbol": R.symbol, "ts": R.ts, "lo": lo, "hi": hi})
    T.to_parquet(f, index=False)
    return R.merge(T, on=["symbol", "ts"], how="left")


def predict(R: pd.DataFrame) -> pd.DataFrame:
    for q in QLO: R[f"lo{q}"] = np.nan
    for q in QHI: R[f"hi{q}"] = np.nan
    for M in sorted(R.month[(R.month >= DEV0)].unique()):
        m0 = int(pd.Timestamp(M + "-01", tz="UTC").timestamp()*1000)
        tr = (R.ts <= m0 - DAY) & R.lo.notna() & R.pct_m.notna()
        te = (R.month == M) & R.pct_m.notna()
        X, Xt = R.loc[tr, INPUTS].astype(float), R.loc[te, INPUTS].astype(float)
        for tgt, qs in (("lo", QLO), ("hi", QHI)):
            for q in qs:
                m = HistGradientBoostingRegressor(loss="quantile", quantile=q, **PARAMS).fit(X, R.loc[tr, tgt])
                R.loc[te, f"{tgt}{q}"] = m.predict(Xt)
        print(f"  {M}: trained on {int(tr.sum()):,}", flush=True)
    return R


def trade(h, l, c, lo_q, hi_q, lo_01):
    """One spike. Returns (filled, px at 1x incl. stop slippage, exit bar, leverage, s)."""
    s = max(0.05, lo_q - lo_01) + 0.02
    lev = int(min(10, np.floor(0.8/s)))
    if hi_q - lo_q < 0.04 or lev < 1:
        return False, 0.0, 0, 0, s
    if lo_q >= 0:                                    # model expects no dip: buy at E
        j, fill = -1, 1.0
    else:
        hit = l <= lo_q
        if not hit.any():
            return False, 0.0, 0, lev, s
        j = int(np.argmax(hit)); fill = 1 + lo_q
    tp = (1 + hi_q)/fill - 1
    if j >= 0 and (l[j] + 1)/fill - 1 <= -s:           # the fill bar already went through the stop
        return True, -s - SLIP, j, lev, s
    hh, ll, cc = (h[j+1:] + 1)/fill - 1, (l[j+1:] + 1)/fill - 1, (c[j+1:] + 1)/fill - 1
    if len(hh) == 0:
        return True, 0.0, WIN - 1, lev, s
    up, dn = hh >= tp, ll <= -s
    fu = int(np.argmax(up)) if up.any() else 10**9; fd = int(np.argmax(dn)) if dn.any() else 10**9
    if fd <= fu and fd < 10**9:
        return True, -s - SLIP, j + 1 + fd, lev, s
    if fu < 10**9:
        return True, tp, j + 1 + fu, lev, s
    return True, float(cc[-1]), WIN - 1, lev, s


def simulate(t_in, t_out, ret, f=0.10, max_open=10):
    eq = 1.0; open_ = []
    for i in np.argsort(t_in, kind="stable"):
        while open_ and open_[0][0] <= t_in[i]:
            _, m, rr = open_.pop(0); eq += m*rr
        if eq <= 1e-6: break
        m = f*eq
        if len(open_) >= max_open or sum(x[1] for x in open_) + m > eq: continue
        open_.append((t_out[i], m, ret[i])); open_.sort(key=lambda x: x[0])
    for _, m, rr in open_: eq += m*rr
    return eq


def boot(x, day, n=2000):
    rng = np.random.default_rng(0); days = np.unique(day); idx = {d: np.flatnonzero(day == d) for d in days}
    return np.percentile([np.concatenate([x[idx[d]] for d in rng.choice(days, len(days))]).mean() for _ in range(n)], [2.5, 97.5])


def evaluate(P, H, L, C, qlo, qhi, label, mask, verbose=True, immediate=False):
    rows = []
    for r in np.flatnonzero(mask):
        lo_q = 0.0 if immediate else P[f"lo{qlo}"].iat[r]
        f_, px, end, lev, s = trade(H[r], L[r], C[r], lo_q, P[f"hi{qhi}"].iat[r], P["lo0.1"].iat[r] if not immediate else P["lo0.1"].iat[r] - P[f"lo{qlo}"].iat[r])
        rows.append((r, f_, px, end, lev, s))
    D = pd.DataFrame(rows, columns=["r", "filled", "px", "end", "lev", "s"])
    D["ts"] = P.ts.to_numpy()[D.r]; D["month"] = P.month.to_numpy()[D.r]; D["day"] = D.ts // DAY
    F = D[D.filled]
    net1 = (F.px - FEE).to_numpy()
    lo_, hi_ = boot(net1, F.day.to_numpy()) if len(F) > 20 else (np.nan, np.nan)
    tp_hit = (F.px > 0.02).mean() if len(F) else np.nan
    # money: margin 10%, per-trade leverage, liquidation impossible by construction except gap-throughs
    ret = np.maximum(F.lev*(F.px - FEE) - F.lev*FUND8H*(F.end/480), -1.0).to_numpy()
    t_in = (F.ts.to_numpy()//60_000).astype(np.int64); t_out = t_in + 2 + F.end.to_numpy()
    months = sorted(D.month.unique()); wins = []
    for i in range(len(months) - 1):
        m = F.month.isin(months[i:i+2]).to_numpy()
        wins.append(100*simulate(t_in[m], t_out[m], ret[m]))
    wins = np.array(wins)
    out = {"label": label, "spikes": int(len(D)), "fill": float(D.filled.mean()), "tp_hit": float(tp_hit),
           "ev1x": float(net1.mean()) if len(F) else np.nan, "lo": float(lo_), "hi": float(hi_),
           "lev_med": float(F.lev.median()) if len(F) else np.nan,
           "usd_median": float(np.median(wins)) if len(wins) else np.nan, "share_1100": float(np.mean(wins >= 1100)) if len(wins) else np.nan,
           "share_below50": float(np.mean(wins < 50)) if len(wins) else np.nan, "n_windows": int(len(wins))}
    if verbose:
        print(f"  {label:<34} fill {out['fill']*100:4.0f}%  TP {tp_hit*100:4.0f}%  per trade 1x {out['ev1x']*100:+.2f}% [{lo_*100:+.2f},{hi_*100:+.2f}]  "
              f"lev med {out['lev_med']:.0f}x  $100->2mo median ${out['usd_median']:.0f}  >= $1,100 {out['share_1100']*100:.0f}%  < $50 {out['share_below50']*100:.0f}%")
    return out, F


def main() -> int:
    R = pd.read_parquet(OUT_DIR / "direction_rows.parquet")
    R = R[R.score.notna() & R.pct_m.notna()].reset_index(drop=True)
    R = targets(R)
    print(f"{len(R):,} spikes with targets {int(R.lo.notna().sum()):,}; walk-forward quantile models ...", flush=True)
    R = predict(R)
    # pool rows aligned with the cached 24 h paths of §4.20
    Q = pd.read_parquet(OUT_DIR / "direction_rows.parquet")
    P = Q[(Q.pct_m >= 0.85) & Q.lres.notna() & (Q.month >= DEV0)].sort_values("ts").reset_index(drop=True)
    P = P[pd.to_datetime(P.ts, unit="ms", utc=True) < HOLD1].reset_index(drop=True)
    H, L, C = paths(P)
    cols = [c for c in R.columns if c[:2] in ("lo", "hi") and c[2:3] in ("0", "")]
    P = P.merge(R[["symbol", "ts"] + cols], on=["symbol", "ts"], how="left")
    t = pd.to_datetime(P.ts, unit="ms", utc=True)
    dev = ((t < DEV1) & P["lo0.5"].notna()).to_numpy(); hold = ((t >= DEV1) & P["lo0.5"].notna()).to_numpy()

    # calibration of the quantiles on pool dev rows
    print("\ncalibration (pool, dev): share of spikes whose actual lo/hi is BELOW the predicted quantile")
    Dv = P[dev]
    print("  lo: " + "  ".join(f"q{q} {np.mean(Dv.lo < Dv[f'lo{q}'])*100:.0f}%" for q in QLO) +
          "   hi: " + "  ".join(f"q{q} {np.mean(Dv.hi < Dv[f'hi{q}'])*100:.0f}%" for q in QHI))
    print(f"  median predicted dip {Dv['lo0.5'].median()*100:+.1f}% (actual median {Dv.lo.median()*100:+.1f}%), "
          f"predicted high {Dv['hi0.5'].median()*100:+.1f}% (actual {Dv.hi.median()*100:+.1f}%)")
    print(f"  rank skill: spearman(pred dip, actual) {Dv['lo0.5'].corr(Dv.lo, method='spearman'):.3f}, "
          f"spearman(pred high, actual) {Dv['hi0.5'].corr(Dv.hi, method='spearman'):.3f}")

    out = {}
    for lab, msk in (("DEV 2025-03 -> 2026-09 (decides)", dev), ("Oct 1 -> Nov 11 2026 (reported)", hold)):
        print(f"\n=== {lab}: {int(msk.sum())} pool spikes ===")
        prim, F = evaluate(P, H, L, C, 0.5, 0.5, "PRIMARY dip q0.5 / TP q0.5", msk)
        imm, Fi = evaluate(P, H, L, C, 0.5, 0.5, "same TP/stop, immediate entry", msk, immediate=True)
        sec = [evaluate(P, H, L, C, a, b, f"dip q{a} / TP q{b}", msk)[0] for a in (0.3, 0.7) for b in (0.3, 0.7)]
        out[lab] = {"primary": prim, "immediate": imm, "secondary": sec}
        if "DEV" in lab:
            # paired comparison per spike: predicted-dip trade vs immediate trade (unfilled = 0)
            a = pd.Series(0.0, index=np.flatnonzero(msk)); b = a.copy()
            a.loc[P.index[msk][F.r.isin(np.flatnonzero(msk)).to_numpy()[:0]]] = 0
            fa = F.set_index("r").px - FEE; fb = Fi.set_index("r").px - FEE
            a.loc[fa.index] = fa; b.loc[fb.index] = fb
            day = (P.ts.to_numpy()[a.index] // DAY)
            d = (a - b).to_numpy(); dl, dh = boot(d, day)
            passed = bool(prim["lo"] > 0 and dl > 0 and prim["usd_median"] > 100)
            print(f"  per spike, predicted-dip minus immediate: {d.mean()*100:+.2f}pp [{dl*100:+.2f},{dh*100:+.2f}]")
            print("  VERDICT:", "PASS" if passed else "FAIL")
            out["verdict"] = passed
    (OUT_DIR / "predicted_dip_tp.json").write_text(json.dumps(out, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
