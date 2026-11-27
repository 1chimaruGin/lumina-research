#!/usr/bin/env python3
"""
§4.36 Perp straddle: buy-stop at +k and sell-stop at -k from the entry mid; first touch fills (+slip), then trail 15 /
stop 15 from the fill over the rest of the 24 h window. Unfilled = 0. Kill criteria: RESEARCH.md §4.36.

    python research/exit_path/straddle.py
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[0]))
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))

import json

import numpy as np
import pandas as pd

from per_token_exits import DEV0, DEV1, HOLD1, FEE, SLIP, WIN, all_paths, judge, trail, first
from vss.config import OUT_DIR


def straddle(H, L, C, k):
    n = len(H)
    up, dn = first(H >= k), first(L <= -k)
    same = (up == dn) & (up < WIN)
    long_ = (up < dn); short = (dn < up)
    px = np.zeros(n); end = np.full(n, WIN - 1); mae_ = np.zeros(n)
    px[same] = -2*k - FEE - 2*SLIP; end[same] = up[same]; mae_[same] = -2*k
    for side, msk, j in (("L", long_, up), ("S", short, dn)):
        idx = np.flatnonzero(msk)
        if not len(idx):
            continue
        # rebase the remaining path on the fill price, pad with the last close (no extra time)
        jj = j[idx]
        cols = np.arange(WIN)[None, :] + jj[:, None] + 1
        valid = cols < WIN; cc = np.minimum(cols, WIN - 1)
        h, l, c = H[idx[:, None], cc], L[idx[:, None], cc], C[idx[:, None], cc]
        last = C[idx, -1][:, None]
        h = np.where(valid, h, last); l = np.where(valid, l, last); c = np.where(valid, c, last)
        if side == "L":
            f = 1 + k + SLIP
            hh, ll, cl = (1 + h)/f - 1, (1 + l)/f - 1, (1 + c)/f - 1
        else:
            f = 1 - k - SLIP
            hh, ll, cl = 1 - (1 + l)/f, 1 - (1 + h)/f, 1 - (1 + c)/f
        p, e, m = trail(hh.astype(np.float32), ll.astype(np.float32), cl.astype(np.float32), 0.15, 0.15)
        px[idx] = p; end[idx] = np.minimum(e + jj + 1, WIN - 1); mae_[idx] = m
    filled = long_ | short | same
    return px, end, mae_, filled, short, same


def main() -> int:
    R = pd.read_parquet(OUT_DIR / "direction_rows.parquet").sort_values("ts").reset_index(drop=True)
    H, L, C = all_paths(R)
    ok = np.isfinite(H).all(1) & np.isfinite(L).all(1) & np.isfinite(C).all(1)
    H, L, C = np.nan_to_num(H), np.nan_to_num(L), np.nan_to_num(C)
    t = pd.to_datetime(R.ts, unit="ms", utc=True)
    base = ok & R.lres.notna().to_numpy() & (R.month >= DEV0).to_numpy()
    pct = R.pct_m.to_numpy()
    sets = {"DEV pool A": base & (pct >= 0.85) & (t < DEV1).to_numpy(),
            "DEV band 0.50-0.85": base & (pct >= 0.5) & (pct < 0.85) & (t < DEV1).to_numpy(),
            "OCT-NOV pool A": base & (pct >= 0.85) & (t >= DEV1).to_numpy() & (t < HOLD1).to_numpy()}
    lt = trail(H, L, C, 0.15, 0.15)
    res = {}
    for k in (0.02, 0.03, 0.05):
        px, end, mae_, filled, short, same = straddle(H, L, C, k)
        print(f"\n=== straddle k={k*100:.0f}% (unfilled = 0) ===")
        for lab, m in sets.items():
            r = judge(R, f"{lab} fill {filled[m].mean()*100:.0f}% short {short[m & filled].mean()*100:.0f}%", px, end, mae_, lt[0], m)
            fm = m & filled
            print(f"      per filled trade {px[fm].mean()*100:+.2f}%  same-bar double touch {same[fm].mean()*100:.1f}%")
            res[f"k{k} {lab}"] = r
    for lab, m in sets.items():
        res[f"longT15 {lab}"] = judge(R, f"reference: long trail 15 now, {lab}", *lt, lt[0], m)
    p, b = res["k0.03 DEV pool A"], res["k0.03 DEV band 0.50-0.85"]
    passed = bool(p["lo"] > 0 and p["vsT15"] >= 0.005 and p["vsT15_lo"] > 0 and b["ev"] > 0 and b["lo"] > 0 and all(v > 0 for v in p["years"].values()))
    print("\nVERDICT (k=3%, dev):", "PASS" if passed else "FAIL")
    res["pass"] = passed
    (OUT_DIR / "straddle.json").write_text(json.dumps(res, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
