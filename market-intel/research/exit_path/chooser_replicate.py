#!/usr/bin/env python3
"""
§4.31 Replicate the long + short per-spike exit chooser of §4.30c on spikes it was not selected on, under
alternative model settings, and split by side. Kill criteria: RESEARCH.md §4.31.

    python research/exit_path/chooser_replicate.py
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[0]))
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1] / "data"))

import json

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor

from causal_pct import ALL
from live.model import PARAMS
from per_token_exits import (CM, DAY, DEV0, DEV1, HOLD1, WIN, all_paths, coin_memory, first, judge, policy_matrix)
from vss.config import OUT_DIR

SETTINGS = {"base": PARAMS,
            "d2_leaf100": dict(PARAMS, max_depth=2, min_samples_leaf=100, max_iter=200),
            "d4_lr03": dict(PARAMS, max_depth=4, min_samples_leaf=40, max_iter=300, learning_rate=0.03),
            "d3_leaf200": dict(PARAMS, max_depth=3, min_samples_leaf=200, max_iter=300)}


def main() -> int:
    R = pd.read_parquet(OUT_DIR / "direction_rows.parquet").sort_values("ts").reset_index(drop=True)
    H, L, C = all_paths(R)
    ok = np.isfinite(H).all(1) & np.isfinite(L).all(1) & np.isfinite(C).all(1)
    H, L, C = np.nan_to_num(H), np.nan_to_num(L), np.nan_to_num(C)
    lo = np.where(ok, L.min(1), np.nan); hi = np.where(ok, H.max(1), np.nan); ret = np.where(ok, C[:, -1], np.nan)
    fd, fu = first(L <= -0.10), first(H >= 0.10)
    dump = np.where(ok, np.where((fd < WIN) & (fd <= fu), 1.0, np.where(fu < WIN, 0.0, 0.5)), np.nan)
    pol = policy_matrix(H, L, C); pol.update(policy_matrix(H, L, C, short=True))
    pol = {k: tuple(np.where(ok, a, np.nan) for a in v) for k, v in pol.items()}
    t15 = pol["LT15"][0]
    R = pd.concat([R, coin_memory(R, lo, hi, dump, ret, t15)], axis=1)
    R["sig24"] = R.vol60*np.sqrt(WIN)

    t = pd.to_datetime(R.ts, unit="ms", utc=True)
    base = ok & R.lres.notna().to_numpy() & (R.month >= DEV0).to_numpy() & (t < DEV1).to_numpy()
    pool = base & (R.pct_m >= 0.85).to_numpy()
    band = base & (R.pct_m >= 0.50).to_numpy() & (R.pct_m < 0.85).to_numpy()
    scored = ok & R.lres.notna().to_numpy() & (R.month >= DEV0).to_numpy() & (t < HOLD1).to_numpy() & (R.pct_m >= 0.50).to_numpy()
    print(f"dev pool A {pool.sum():,}; independent band 0.50-0.85 {band.sum():,}", flush=True)
    months = sorted(R.month[scored].unique())
    m0 = {M: int(pd.Timestamp(M + "-01", tz="UTC").timestamp()*1000) for M in months}
    X = R[ALL + ["pct_m", "sig24"] + CM].astype(float)
    names = list(pol.keys())

    def choose(params, keys):
        pred = {k: np.full(len(R), np.nan) for k in keys}
        for M in months:
            tr = (R.ts.to_numpy() <= m0[M] - DAY) & ok; te = (R.month == M).to_numpy() & scored
            for k in keys:
                pred[k][te] = HistGradientBoostingRegressor(**params).fit(X[tr], pol[k][0][tr]).predict(X[te])
        Pm = np.column_stack([pred[k] for k in keys]); Pm = np.where(np.isfinite(Pm), Pm, -9)
        pick = Pm.argmax(1)
        A = [np.column_stack([pol[k][j] for k in keys])[np.arange(len(R)), pick] for j in range(3)]
        return A, np.array(keys)[pick]

    res = {}
    print("\n=== 1+2. chooser (48 policies) under each model setting ===", flush=True)
    for sname, params in SETTINGS.items():
        A, picked = choose(params, names)
        res[sname] = {"pool": judge(R, f"{sname:<11} POOL A", *A, t15, pool),
                      "band": judge(R, f"{sname:<11} band 0.50-0.85", *A, t15, band)}
        if sname == "base":
            print("\n=== 3. where it comes from (base setting, pool A) ===")
            side = np.array([p[0] for p in picked])
            for s_ in ("L", "S"):
                m = pool & (side == s_)
                print(f"  picked {'long ' if s_ == 'L' else 'short'}: {m.sum():>5} spikes  EV {np.nanmean(A[0][m])*100:+.2f}%   "
                      f"same spikes long trail15 {np.nanmean(t15[m])*100:+.2f}%")
                res[f"side_{s_}"] = {"n": int(m.sum()), "ev": float(np.nanmean(A[0][m]))}
            m = band & (side == "S"); print(f"  band: picked short on {m.sum()/band.sum()*100:.0f}% (pool {np.mean(side[pool] == 'S')*100:.0f}%)")
            Ad, _ = choose(params, ["LHOLD", "SHOLD"])
            res["dir_only_hold"] = judge(R, "direction-only (long/short HOLD)", *Ad, t15, pool)
            res["picked_month"] = pd.Series(side[pool]).groupby(R.month.to_numpy()[pool]).apply(lambda x: float(np.mean(x == "S"))).to_dict()
            print("  short share by month: " + " ".join(f"{k[2:]}:{v*100:.0f}%" for k, v in res["picked_month"].items()), flush=True)
    c1 = res["base"]["band"]["lo"] > 0 and res["base"]["band"]["ev"] > 0
    c2 = sum(res[k]["pool"]["lo"] > 0 for k in SETTINGS if k != "base") >= 2
    print(f"\nVERDICT: independent band {'PASS' if c1 else 'FAIL'}; model robustness {'PASS' if c2 else 'FAIL'} -> {'PASS' if c1 and c2 else 'FAIL'}")
    res["pass"] = bool(c1 and c2)
    (OUT_DIR / "chooser_replicate.json").write_text(json.dumps(res, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
