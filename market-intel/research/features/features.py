#!/usr/bin/env python3
"""
Entry-time features and full minute paths for every qualifying spike.

    python features.py --from 2025-09-15 --to 2026-09-13

Two things the existing scan cannot give us.

FEATURES. It stores only the spike bar's high and close against its own open.
Everything below is measured against what is NORMAL FOR THAT TOKEN -- a +5%
spike minute on a coin that usually moves 0.3% a minute is a different event
from +5% on one that usually moves 3%, and nothing in the project so far has
told those apart.

PATHS. It stores summary statistics -- peak, trough, worst-before, worst-after.
You cannot simulate a trailing stop from summary statistics; you need the bars in
order. So the 1,440 minutes after entry are kept for every spike, as ratios to
the entry price, in a single float32 array.

Every feature here is computed from bars STRICTLY BEFORE the entry bar. The one
exception is deliberate and marked: `sofar` and `mkt60` count other tokens'
spikes, and are cut at the current spike's timestamp rather than the day's end.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from vss import klines                                         # noqa: E402
from vss.config import OUT_DIR                                 # noqa: E402
from weekly_spikes import exclusion_set                        # noqa: E402

MA_N = 10
HORIZON = 24*60                 # minutes of path kept after entry
LOOKBACK = 7*24*60              # bars of history a symbol needs before a spike


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="d0", default="2025-09-15")
    ap.add_argument("--to", dest="d1", default="2026-09-13")
    ap.add_argument("--thr", type=float, default=100.0)
    ap.add_argument("--min-qv", type=float, default=300_000.0)
    ap.add_argument("--exclude-top", type=int, default=50)
    ap.add_argument("--out", default="feat")
    a = ap.parse_args()

    t0 = int(pd.Timestamp(a.d0, tz="UTC").timestamp()*1000)
    t1 = int(pd.Timestamp(a.d1, tz="UTC").timestamp()*1000) + 86_399_000
    syms = klines.stored_symbols("um")
    majors, stables = exclusion_set(a.exclude_top)

    def base_of(s):
        b = s[:-4] if s.endswith("USDT") else s
        return b[4:] if b.startswith("1000") else b

    syms = [s for s in syms if base_of(s) not in majors
            and base_of(s) not in stables]
    print(f"{a.d0} .. {a.d1} | {len(syms)} symbols", flush=True)

    rows, paths = [], []
    for k, sym in enumerate(syms, 1):
        try:
            d = klines.load("um", sym)
        except Exception:                                       # noqa: BLE001
            continue
        if len(d) < 3000:
            continue
        ts = d["ts"].to_numpy()
        v = d["volume"].to_numpy(dtype=float)
        qv = d["quote_volume"].to_numpy(dtype=float)
        s = pd.Series(v)
        prev = s.shift(1).to_numpy()
        ma = s.shift(1).rolling(MA_N, min_periods=MA_N).mean().to_numpy()
        with np.errstate(divide="ignore", invalid="ignore"):
            r5 = np.where(prev > 0, v/prev, np.nan)
            r1 = np.where(ma > 0, v/ma, np.nan)
        ok = ((ts >= t0) & (ts <= t1) & (r5 >= a.thr) & (r1 >= a.thr)
              & (qv >= a.min_qv))
        ok = np.nan_to_num(ok, nan=0).astype(bool)
        if not ok.any():
            continue

        O = d["open"].to_numpy(); HI = d["high"].to_numpy()
        LO = d["low"].to_numpy(); CL = d["close"].to_numpy()
        n = len(d)
        # one-minute log returns, for the volatility that normalises everything
        with np.errstate(divide="ignore", invalid="ignore"):
            lr = np.diff(np.log(np.where(CL > 0, CL, np.nan)), prepend=np.nan)
        lrs = pd.Series(lr)
        vol60 = lrs.rolling(60, min_periods=30).std().to_numpy()
        vol240 = lrs.rolling(240, min_periods=120).std().to_numpy()
        tr = np.maximum(HI - LO,
                        np.maximum(np.abs(HI - np.roll(CL, 1)),
                                   np.abs(LO - np.roll(CL, 1))))
        atr60 = pd.Series(tr).rolling(60, min_periods=30).mean().to_numpy()
        hi24 = pd.Series(HI).rolling(1440, min_periods=240).max().to_numpy()
        lo24 = pd.Series(LO).rolling(1440, min_periods=240).min().to_numpy()
        hi7d = pd.Series(HI).rolling(LOOKBACK, min_periods=1440).max().to_numpy()
        qv60 = pd.Series(qv).rolling(60, min_periods=30).sum().to_numpy()

        idx = np.flatnonzero(ok)
        last_spike = -1
        for i in idx:
            i = int(i)
            e = i + 1
            m0 = e + 1
            if m0 + 60 >= n or i < 1441:
                continue
            en = (HI[e] + LO[e]) / 2.0
            if not np.isfinite(en) or en <= 0:
                continue
            so, sh, sl_, sc = O[i], HI[i], LO[i], CL[i]
            if so <= 0:
                continue
            # --- the spike bar, shaped ------------------------------------
            rng = (sh - sl_)/so
            body = (sc - so)/so
            up_w = (sh - max(so, sc))/so
            dn_w = (min(so, sc) - sl_)/so
            # --- what is normal for THIS token ----------------------------
            # p is the previous bar: every normaliser is computed there, so
            # nothing leaks from the spike bar into its own yardstick.
            p = i - 1
            vol = vol60[p] if np.isfinite(vol60[p]) and vol60[p] > 0 else np.nan
            atr = atr60[p]/CL[p] if np.isfinite(atr60[p]) and CL[p] > 0 else np.nan
            rr = hi24[p] - lo24[p]
            def back(m):
                j = i - m
                return (CL[p]/CL[j] - 1.0) if j >= 0 and CL[j] > 0 else np.nan
            row = {
                "symbol": sym, "ts": int(ts[i]),
                "r5": float(r5[i]), "r1": float(r1[i]), "qv": float(qv[i]),
                # spike bar
                "s_hi": sh/so - 1.0, "s_lo": sl_/so - 1.0, "s_cl": sc/so - 1.0,
                "s_rng": rng, "s_body": body,
                "s_upw": up_w, "s_dnw": dn_w,
                "s_close_pos": (sc - sl_)/(sh - sl_) if sh > sl_ else 0.5,
                # normalised by the token's own recent behaviour
                "z_cl": (sc/so - 1.0)/vol if vol == vol else np.nan,
                "z_rng": rng/vol if vol == vol else np.nan,
                "z_rng_atr": rng/atr if atr == atr and atr > 0 else np.nan,
                "vol60": vol, "atr60": atr,
                # momentum going in
                "m5": back(5), "m15": back(15), "m60": back(60), "m240": back(240),
                # where in its own range
                "pos24": ((CL[p] - lo24[p])/rr) if rr > 0 else np.nan,
                "from_hi7": (CL[p]/hi7d[p] - 1.0) if hi7d[p] > 0 else np.nan,
                # liquidity going in
                "qv60_prev": float(qv60[p]),
                "qv_share": float(qv[i]/qv60[p]) if qv60[p] > 0 else np.nan,
                # repeat structure
                "since_last": (i - last_spike) if last_spike > 0 else -1,
                # outcomes
                "entry": en,
            }
            j = min(m0 + HORIZON, n)
            seg_h = HI[m0:j]/en
            seg_l = LO[m0:j]/en
            seg_c = CL[m0:j]/en
            pk = int(np.argmax(seg_h))
            row.update({
                "max_gain": float(seg_h.max() - 1.0),
                "min_draw": float(seg_l.min() - 1.0),
                "worst_pre": float(seg_l[:pk+1].min() - 1.0),
                "worst_post": float(seg_l[pk:].min() - 1.0),
                "peak_min": pk + 1,
                "end_ret": float(seg_c[-1] - 1.0),
                "bars": len(seg_h)})
            P = np.full((HORIZON, 3), np.nan, dtype=np.float32)
            m = len(seg_h)
            P[:m, 0] = seg_h
            P[:m, 1] = seg_l
            P[:m, 2] = seg_c
            paths.append(P)
            rows.append(row)
            last_spike = i
        if k % 120 == 0:
            print(f"  {k}/{len(syms)} symbols, {len(rows):,} spikes", flush=True)

    # The sort permutation must be captured BEFORE reset_index, or it is lost
    # and the paths end up attached to the wrong rows -- silently, since both
    # arrays are the right length.
    F = pd.DataFrame(rows)
    order = F.sort_values("ts").index.to_numpy()
    F = F.loc[order].reset_index(drop=True)
    A = np.stack([paths[i] for i in order]).astype(np.float32)

    t = pd.to_datetime(F.ts, unit="ms", utc=True)
    F["date"] = t.dt.strftime("%Y-%m-%d")
    F["hour"] = t.dt.hour
    F["dow"] = t.dt.dayofweek
    F["quarter"] = t.dt.to_period("Q").astype(str)
    # Market state, cut at this spike and never beyond it.
    F["sofar"] = F.groupby("date").cumcount()
    ts_ = F.ts.to_numpy()
    F["mkt60"] = [int(((ts_ >= x - 3_600_000) & (ts_ < x)).sum()) for x in ts_]
    F["n_today"] = F.groupby(["date", "symbol"]).cumcount() + 1

    F.to_csv(OUT_DIR / f"{a.out}.csv", index=False)
    np.save(OUT_DIR / f"{a.out}_paths.npy", A)
    print(f"\n{len(F):,} spikes | {A.shape} paths "
          f"({A.nbytes/1e6:.0f} MB) | {F.symbol.nunique()} tokens")
    print(f"-> {OUT_DIR / f'{a.out}.csv'}  and  {a.out}_paths.npy")
    return 0


if __name__ == "__main__":
    sys.exit(main())
