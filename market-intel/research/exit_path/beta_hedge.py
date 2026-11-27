#!/usr/bin/env python3
"""
§4.32 Beta-hedged spike trades: long the spike coin (trail 15 / ±15 bracket from §4.30), short beta x BTC
over the same bars. Kill criteria: RESEARCH.md §4.32.

    python research/exit_path/beta_hedge.py
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[0]))
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))

import json

import numpy as np
import pandas as pd

from live.common import MIN
from per_token_exits import DAY, DEV0, DEV1, HOLD1, all_paths, boot, bracket, judge, trail
from vss import klines
from vss.config import OUT_DIR

H1 = 60*MIN


def hourly(d: pd.DataFrame, a: int, b: int) -> np.ndarray:
    x = d[(d.ts >= a) & (d.ts < b) & (d.ts % H1 == 0)]
    return x.set_index("ts").close.astype(float)


def main() -> int:
    R = pd.read_parquet(OUT_DIR / "direction_rows.parquet").sort_values("ts").reset_index(drop=True)
    H, L, C = all_paths(R)
    ok = np.isfinite(H).all(1) & np.isfinite(L).all(1) & np.isfinite(C).all(1)
    t = pd.to_datetime(R.ts, unit="ms", utc=True)
    pool = (R.pct_m >= 0.85).to_numpy() & ok & R.lres.notna().to_numpy() & (R.month >= DEV0).to_numpy() & (t < HOLD1).to_numpy()
    P = R[pool].reset_index(drop=True); H, L, C = H[pool], L[pool], C[pool]
    dev = (pd.to_datetime(P.ts, unit="ms", utc=True) < DEV1).to_numpy(); hold = ~dev
    print(f"pool A dev {dev.sum():,}, Oct-Nov {hold.sum():,}", flush=True)

    btc = klines.load("um", "BTCUSDT"); bt = btc.ts.to_numpy(); bh = btc.high.to_numpy(float); bl = btc.low.to_numpy(float); bc = btc.close.to_numpy(float)
    bidx = pd.Series(np.arange(len(bt)), index=bt)
    b_hour = btc[btc.ts % H1 == 0].set_index("ts").close.astype(float)

    beta = np.full(len(P), np.nan)
    for sym, g in P.groupby("symbol"):
        d = klines.load("um", sym)
        dh = d[d.ts % H1 == 0].set_index("ts").close.astype(float)
        for i, ts in zip(g.index, g.ts):
            a = ts - 7*DAY
            x = dh[(dh.index >= a) & (dh.index < ts)]; y = b_hour.reindex(x.index)
            m = np.isfinite(x.to_numpy()) & np.isfinite(y.to_numpy())
            if m.sum() < 72:
                continue
            rx, ry = np.diff(np.log(x.to_numpy()[m])), np.diff(np.log(y.to_numpy()[m]))
            beta[i] = np.clip(np.cov(rx, ry)[0, 1]/np.var(ry, ddof=1), 0, 3) if np.var(ry) > 0 else np.nan
    print(f"beta: median {np.nanmedian(beta):.2f}, p10 {np.nanpercentile(beta, 10):.2f}, p90 {np.nanpercentile(beta, 90):.2f}, missing {np.isnan(beta).mean()*100:.1f}%", flush=True)

    def btc_ret(end):
        out = np.full(len(P), np.nan)
        for k, (ts, e) in enumerate(zip(P.ts.to_numpy(), end)):
            i = bidx.get(ts + MIN); j = bidx.get(ts + (2 + int(e))*MIN)
            if i is None or j is None:
                continue
            out[k] = bc[j]/((bh[i] + bl[i])/2) - 1
        return out

    res = {}
    t15 = trail(H, L, C, 0.15, 0.15)
    arms = {"trail15": t15, "bracket15": bracket(H, L, C, 0.15, 0.15)}
    for an, (px, end, mae_) in arms.items():
        br = btc_ret(end)
        okb = np.isfinite(br) & np.isfinite(beta)
        for bn, b in (("beta", beta), ("beta=1", np.ones(len(P)))):
            hedged = px - b*br - 0.0008
            print(f"\n=== {an}, hedge {bn} ===")
            for lab, msk in (("DEV", dev & okb), ("OCT-NOV", hold & okb)):
                r0 = judge(P, f"{lab} unhedged", px, end, mae_, t15[0], msk)
                r1 = judge(P, f"{lab} hedged", hedged, end, mae_, t15[0], msk)
                d = hedged[msk] - px[msk]; dl, dh = boot(d, P.ts.to_numpy()[msk]//DAY)
                mm0 = pd.Series(px[msk]).groupby(P.month.to_numpy()[msk]).mean().std()
                mm1 = pd.Series(hedged[msk]).groupby(P.month.to_numpy()[msk]).mean().std()
                print(f"    hedged - unhedged {d.mean()*100:+.2f}pp [{dl*100:+.2f},{dh*100:+.2f}]   std of monthly means {mm0*100:.2f}% -> {mm1*100:.2f}%"
                      f"   mean BTC move over trade {np.mean(br[msk])*100:+.2f}%")
                res[f"{an} {bn} {lab}"] = {"unhedged": r0, "hedged": r1, "diff": float(d.mean()), "diff_lo": float(dl), "diff_hi": float(dh),
                                           "mstd0": float(mm0), "mstd1": float(mm1)}
    p = res["trail15 beta DEV"]["hedged"]
    passed = bool(p["lo"] > 0 and all(v > 0 for v in p["years"].values()))
    print("\nVERDICT (trail 15, beta hedge, dev):", "PASS" if passed else "FAIL")
    res["pass"] = passed
    (OUT_DIR / "beta_hedge.json").write_text(json.dumps(res, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
