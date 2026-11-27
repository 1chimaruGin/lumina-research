#!/usr/bin/env python3
"""
Sweep the barrier x horizon grid — the last unsearched dimension.

    python barrier_grid.py --sample 20000

Every result so far was measured at one arbitrary setting (+/-30% over 7 days).
That choice fixes the base rate, and the base rate is the term that governs the
whole 90% arithmetic:

    LR needed for 90% precision = 9 x (1 - base) / base

At a 9.6% base that demands 85x. At a 40% base it demands 13.5x. So the grid is
not cosmetic — it decides whether the target is even in range.

For each (barrier, horizon) this reports the baseline end-to-end rate, the best
single condition that survives BOTH halves, and the resulting requirement. One
pass per horizon computes every barrier at once, since the first-touch index for
all levels can be read off the same price path.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from vss import klines                                    # noqa: E402
from vss.config import DATA_DIR, OUT_DIR                  # noqa: E402

_C: dict[str, pd.DataFrame] = {}


def kl(sym: str) -> pd.DataFrame:
    if sym not in _C:
        if len(_C) >= 30:
            _C.pop(next(iter(_C)))
        _C[sym] = klines.load("um", sym)[["ts", "open", "high", "low"]]
    return _C[sym]


def outcomes(ev: pd.DataFrame, barriers: list[float], days: int) -> dict:
    """
    {barrier: array of 1/0/nan} — one pass over each path covers all barriers.

    1 = +b touched before -b, 0 = otherwise (including never moving), so the
    score is end-to-end and a condition cannot win by simply not moving.
    """
    H = days * 1440
    out = {b: np.full(len(ev), np.nan) for b in barriers}
    pos = {ix: k for k, ix in enumerate(ev.index)}
    for sym, grp in ev.groupby("symbol"):
        d = kl(sym)
        TS = d["ts"].to_numpy(); O = d["open"].to_numpy()
        HI = d["high"].to_numpy(); LO = d["low"].to_numpy()
        for ix, ts0 in zip(grp.index, grp["ts"].to_numpy()):
            i = int(np.searchsorted(TS, ts0)); e = i + 1
            if e + H >= len(d):
                continue
            en = O[e]
            if not np.isfinite(en) or en <= 0:
                continue
            hi = HI[e:e + H]; lo = LO[e:e + H]
            k = pos[ix]
            for b in barriers:
                up, dn = en * (1 + b), en * (1 - b)
                iu = np.argmax(hi >= up) if (hi >= up).any() else 10 ** 9
                il = np.argmax(lo <= dn) if (lo <= dn).any() else 10 ** 9
                out[b][k] = 1.0 if iu < il else 0.0
    return out


def conditions(df: pd.DataFrame, feats: list[str]) -> dict:
    cand = {}
    for f in feats:
        if f not in df or df[f].isna().all():
            continue
        q = df[f].rank(pct=True)
        for lo, hi, lab in ((0.0, 0.20, "bot20"), (0.80, 1.0, "top20"),
                            (0.90, 1.0, "top10")):
            cand[f"{f} {lab}"] = ((q >= lo) & (q < hi)) if hi < 1.0 else (q >= lo)
    return cand


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sample", type=int, default=20000)
    ap.add_argument("--min-n", type=int, default=150)
    args = ap.parse_args()

    src = DATA_DIR / "ml_dataset_depth_all.parquet"
    df = pd.read_parquet(src).reset_index(drop=True)
    if len(df) > args.sample:
        df = df.sample(args.sample, random_state=1).reset_index(drop=True)

    skip = {"up_first", "pumped", "peak", "trough", "mult", "entry", "ts",
            "day", "symbol", "win", "excess_peak", "pumped_excess", "btc_fwd",
            "q", "chain", "base"}
    feats = [c for c in df.columns
             if c not in skip and pd.api.types.is_numeric_dtype(df[c])]
    cand = conditions(df, feats)
    mid = df["day"].quantile(0.5)
    h1, h2 = df["day"] < mid, df["day"] >= mid

    barriers = [0.10, 0.15, 0.20, 0.30, 0.50]
    horizons = [14, 21, 30, 45]
    print(f"{len(df):,} spike-days | {len(cand)} conditions | "
          f"{len(barriers)}x{len(horizons)} grid\n")

    rows = []
    for days in horizons:
        print(f"  horizon {days}d …", flush=True)
        outs = outcomes(df, barriers, days)
        for b in barriers:
            y = outs[b]
            ok = np.isfinite(y)
            if ok.sum() < 500:
                continue
            base = np.nanmean(y) * 100
            b1 = np.nanmean(y[h1.to_numpy() & ok]) * 100
            b2 = np.nanmean(y[h2.to_numpy() & ok]) * 100
            best = None
            for lab, m in cand.items():
                mm = m.fillna(False).to_numpy() & ok
                if mm.sum() < args.min_n:
                    continue
                s = np.nanmean(y[mm]) * 100
                e1 = np.nanmean(y[mm & h1.to_numpy()]) * 100 - b1
                e2 = np.nanmean(y[mm & h2.to_numpy()]) * 100 - b2
                if not (np.isfinite(e1) and np.isfinite(e2) and e1 > 0 and e2 > 0):
                    continue
                if best is None or s > best[1]:
                    best = (lab, s, int(mm.sum()))
            if best is None:
                continue
            lr_need = 9 * (1 - best[1] / 100) / max(best[1] / 100, 1e-9)
            rows.append({"barrier": f"{b:.0%}", "days": days,
                         "base%": base, "best_cond": best[0],
                         "best%": best[1], "n": best[2],
                         "lift": best[1] / max(base, 1e-9),
                         "LR_to_90": lr_need})

    res = pd.DataFrame(rows).sort_values("best%", ascending=False)
    res.to_csv(OUT_DIR / "barrier_grid.csv", index=False)
    print("\nTOP 20 BY ACHIEVED PRECISION (both halves positive)")
    print(res.head(20).to_string(index=False, float_format=lambda v: f"{v:,.2f}"))

    top = res.iloc[0]
    print(f"\nhighest precision anywhere on the grid: {top['best%']:.1f}% "
          f"at {top['barrier']}/{top['days']}d")
    print(f"  condition : {top['best_cond']}  (n={int(top['n'])})")
    print(f"  base rate : {top['base%']:.1f}%   lift {top['lift']:.2f}x")
    print(f"  still needs a {top['LR_to_90']:.1f}x LR for 90%")
    print(f"\n-> {OUT_DIR / 'barrier_grid.csv'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
