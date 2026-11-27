#!/usr/bin/env python3
"""§4.64 Regime switch on BTC's trend: long trail-15 when BTC30 >= 0, straddle k 3% when < 0. Kill criteria: RESEARCH.md §4.64."""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[0]))
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
import json
import numpy as np
import pandas as pd
from per_token_exits import DEV0, DEV1, HOLD1, all_paths, judge, trail
from straddle import straddle
from vss import klines
from vss.config import OUT_DIR

DAY = 86_400_000


def main() -> int:
    R = pd.read_parquet(OUT_DIR / "direction_rows.parquet").sort_values("ts").reset_index(drop=True)
    H, L, C = all_paths(R)
    ok = np.isfinite(H).all(1) & np.isfinite(L).all(1) & np.isfinite(C).all(1)
    H, L, C = np.nan_to_num(H), np.nan_to_num(L), np.nan_to_num(C)
    b = klines.load("um", "BTCUSDT"); bt, bc = b.ts.to_numpy(), b.close.to_numpy(float)
    def btc_ret(days):
        i = np.searchsorted(bt, R.ts.to_numpy(), "right") - 1; j = np.searchsorted(bt, R.ts.to_numpy() - days*DAY, "right") - 1
        return np.where((i >= 0) & (j >= 0), bc[np.maximum(i, 0)]/bc[np.maximum(j, 0)] - 1, np.nan)
    lt = trail(H, L, C, 0.15, 0.15); st = straddle(H, L, C, 0.03)[:3]
    t = pd.to_datetime(R.ts, unit="ms", utc=True); pct = R.pct_m.to_numpy()
    base = ok & R.lres.notna().to_numpy() & (R.month >= DEV0).to_numpy()
    sets = {"DEV pool A": base & (pct >= 0.85) & (t < DEV1).to_numpy(), "DEV band 0.50-0.85": base & (pct >= 0.5) & (pct < 0.85) & (t < DEV1).to_numpy(),
            "OCT-NOV pool A": base & (pct >= 0.85) & (t >= DEV1).to_numpy() & (t < HOLD1).to_numpy()}
    res = {}
    for days in (30, 14, 60):
        up = btc_ret(days) >= 0
        for lab_map, upmask in ((f"BTC{days}: up->trail, down->straddle", up), (f"BTC{days} REVERSED (control)", ~up)):
            A = [np.where(upmask, lt[j], st[j]) for j in range(3)]
            print(f"\n=== {lab_map} ===")
            for lab, m in sets.items():
                res[f"{lab_map} | {lab}"] = judge(R, f"{lab} ({np.mean(upmask[m])*100:.0f}% trail)", *A, lt[0], m)
    p, b2 = res["BTC30: up->trail, down->straddle | DEV pool A"], res["BTC30: up->trail, down->straddle | DEV band 0.50-0.85"]
    passed = bool(p["lo"] > 0 and p["vsT15"] >= 0.005 and p["vsT15_lo"] > 0 and b2["ev"] > 0 and b2["lo"] > 0 and all(v > 0 for v in p["years"].values()))
    print("\nVERDICT (BTC30 switch, dev):", "PASS" if passed else "FAIL")
    res["pass"] = passed
    (OUT_DIR / "regime_switch_btc.json").write_text(json.dumps(res, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
