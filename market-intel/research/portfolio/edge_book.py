#!/usr/bin/env python3
"""§4.67 Combined book of weak edges (carry + straddle + trail-15), risk parity + vol target. Kill criteria: RESEARCH.md §4.67."""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
for sub in ("portfolio", "carry", "exit_path"):
    _sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1] / sub))
import json
import numpy as np
import pandas as pd
from intraday_reversal import stats
from xvenue_carry import panel as carry_panel, run as carry_run
from per_token_exits import all_paths, trail
from straddle import straddle
from vss.config import OUT_DIR

MIN, DAY = 60_000, 86_400_000
DEV0, DEV1 = "2025-03", "2026-10"
SLOT, TARGET = 0.05, 0.40/np.sqrt(365)


def main() -> int:
    Bc = carry_run(carry_panel(), 0.0005, 1.0).set_index("day").ret.rename("carry")
    R = pd.read_parquet(OUT_DIR / "direction_rows.parquet").sort_values("ts").reset_index(drop=True)
    H, L, C = all_paths(R)
    ok = np.isfinite(H).all(1) & np.isfinite(L).all(1) & np.isfinite(C).all(1)
    H, L, C = np.nan_to_num(H), np.nan_to_num(L), np.nan_to_num(C)
    pool = ok & R.lres.notna().to_numpy() & (R.pct_m >= 0.85).to_numpy() & (R.month >= DEV0).to_numpy()
    sleeves = {"carry": Bc}
    for name, (px, end) in (("straddle", straddle(H, L, C, 0.03)[:2]), ("trail15", trail(H, L, C, 0.15, 0.15)[:2])):
        exit_day = (R.ts.to_numpy() + (2 + end)*MIN) // DAY
        sleeves[name] = pd.Series(px[pool]*SLOT, index=exit_day[pool]).groupby(level=0).sum().rename(name)
    S = pd.concat(sleeves.values(), axis=1)
    S = S.reindex(pd.RangeIndex(S.index.min(), S.index.max() + 1)).fillna(0.0)
    S = S[S.index >= pd.Timestamp("2025-01-01").value // 10**6 // DAY]
    vol = S.rolling(90, min_periods=60).std().shift(1)
    w = (1/vol).div((1/vol).sum(axis=1), axis=0)
    raw = (w*S).sum(axis=1)
    scale = (TARGET/raw.rolling(90, min_periods=60).std().shift(1)).clip(upper=5.0)
    book = (raw*scale).dropna()
    B = pd.DataFrame({"net": book}); B["month"] = pd.to_datetime(B.index*DAY, unit="ms").strftime("%Y-%m")
    dev = (B.month >= DEV0) & (B.month < DEV1)
    print("daily correlations (dev):"); print(S.loc[B.index[dev]].corr().round(3).to_string())
    print(f"avg weights (dev): " + "  ".join(f"{c} {w.loc[B.index[dev], c].mean():.2f}" for c in S.columns) + f"   avg scale {scale.loc[B.index[dev]].mean():.2f}x")
    res = {}
    for c in S.columns:
        x = S.loc[B.index[dev], c]
        print(f"  sleeve {c:<9} mean/day {x.mean()*100:+.4f}%  Sharpe {x.mean()/x.std()*np.sqrt(365):+.2f}")
    for per, msk in (("DEV", dev), ("OCT-NOV", B.month >= DEV1)):
        if msk.sum() >= 10:
            res[per] = stats(B[msk], "net", f"{per} combined book (vol target 40%)")
    p = res["DEV"]
    passed = bool(p["lo"] > 0 and p["sharpe"] >= 2 and all(v > 0 for v in p["years"].values()))
    print("\nVERDICT (combined book, dev):", "PASS" if passed else "FAIL")
    res["pass"] = passed
    (OUT_DIR / "edge_book.json").write_text(json.dumps(res, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
