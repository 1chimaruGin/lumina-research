#!/usr/bin/env python3
"""
Broad hypothesis sweep, scored end-to-end so it cannot be gamed.

    python experiment_sweep.py --barrier 0.30 --days 7
    python experiment_sweep.py --barrier 0.20 --days 7 --pairs

THE OBJECTIVE, and why it is this one.

Optimising "direction given the coin moved" produced a rule that hit 88% — and
was NET WORSE than doing nothing, because selecting for "price flat despite
spikes" selects for low volatility, and low volatility persists. The coin no
longer moved, so the direction it moved in stopped mattering:

    rule      resolves 10.4%  x  up-first 84.1%  =  8.7% end-to-end
    baseline  resolves 13.3%  x  up-first 76.2%  = 10.1% end-to-end

So every hypothesis here is scored on the PRODUCT:

    score = P(+barrier touched before -barrier, within `days`)

counted over ALL events the condition fires on, including the ones that never
move. A condition can only win by improving movement and direction together,
which is the thing an actual trade needs.

Each candidate also reports its two halves, because with this many hypotheses
the best in-sample number is nearly always noise. `edge_1h` and `edge_2h` both
being positive is the minimum bar for taking a result seriously.
"""

from __future__ import annotations

import argparse
import itertools
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from vss import klines                                    # noqa: E402
from vss.config import DATA_DIR, OUT_DIR                  # noqa: E402

_C: dict[str, pd.DataFrame] = {}
_FWD: dict[tuple, np.ndarray] = {}


def kl(sym: str) -> pd.DataFrame:
    if sym not in _C:
        if len(_C) >= 30:
            _C.pop(next(iter(_C)))
        _C[sym] = klines.load("um", sym)[["ts", "open", "high", "low"]]
    return _C[sym]


def outcome_column(ev: pd.DataFrame, barrier: float, days: int) -> np.ndarray:
    """
    1 = +barrier first, 0 = -barrier first or never moved.

    Computed once for every event, so the sweep is just boolean masks over a
    precomputed vector rather than thousands of re-scans.
    """
    H = days * 1440
    out = np.zeros(len(ev), dtype=float)
    out[:] = np.nan
    for sym, grp in ev.groupby("symbol"):
        d = kl(sym)
        TS = d["ts"].to_numpy(); O = d["open"].to_numpy()
        HI = d["high"].to_numpy(); LO = d["low"].to_numpy()
        for pos, ts0 in zip(grp.index, grp["ts"].to_numpy()):
            i = int(np.searchsorted(TS, ts0)); e = i + 1
            if e + H >= len(d):
                continue
            en = O[e]
            if not np.isfinite(en) or en <= 0:
                continue
            hi = HI[e:e + H]; lo = LO[e:e + H]
            up = en * (1 + barrier); dn = en * (1 - barrier)
            iu = np.argmax(hi >= up) if (hi >= up).any() else 10 ** 9
            il = np.argmax(lo <= dn) if (lo <= dn).any() else 10 ** 9
            out[ev.index.get_loc(pos)] = 1.0 if iu < il else 0.0
    return out


def candidates(df: pd.DataFrame, feats: list[str], pairs: bool) -> dict:
    """Single-feature quantile cuts, optionally all pairs of the strong ones."""
    cand = {}
    for f in feats:
        if f not in df or df[f].isna().all():
            continue
        q = df[f].rank(pct=True)
        for lo, hi, lab in ((0.0, 0.20, "bot20"), (0.0, 0.50, "bot50"),
                            (0.50, 1.0, "top50"), (0.80, 1.0, "top20"),
                            (0.90, 1.0, "top10"), (0.40, 0.60, "mid20")):
            cand[f"{f} {lab}"] = (q >= lo) & (q < hi if hi < 1.0 else q <= 1.0)
    if pairs:
        keys = list(cand)[:40]
        for a, b in itertools.combinations(keys, 2):
            if a.split()[0] == b.split()[0]:
                continue
            cand[f"{a} & {b}"] = cand[a] & cand[b]
    return cand


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--barrier", type=float, default=0.30)
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--min-n", type=int, default=200)
    ap.add_argument("--pairs", action="store_true")
    ap.add_argument("--sample", type=int, default=25000)
    ap.add_argument("--data", default=None)
    args = ap.parse_args()

    src = Path(args.data) if args.data else DATA_DIR / "ml_dataset_depth_all.parquet"
    if not src.exists():
        sys.exit(f"missing {src} — build it first")
    df = pd.read_parquet(src).reset_index(drop=True)
    if len(df) > args.sample:
        df = df.sample(args.sample, random_state=1).reset_index(drop=True)
    print(f"{len(df):,} spike-days | +/-{args.barrier:.0%} / {args.days}d")

    y = outcome_column(df, args.barrier, args.days)
    df["Y"] = y
    df = df[df["Y"].notna()].reset_index(drop=True)
    base = df["Y"].mean() * 100
    mid = df["day"].quantile(0.5)
    h1, h2 = df["day"] < mid, df["day"] >= mid
    b1, b2 = df.loc[h1, "Y"].mean() * 100, df.loc[h2, "Y"].mean() * 100
    print(f"BASELINE end-to-end P(+{args.barrier:.0%} first) = {base:.2f}%  "
          f"(1st half {b1:.2f}%, 2nd {b2:.2f}%)\n")

    skip = {"Y", "up_first", "pumped", "peak", "trough", "mult", "entry",
            "ts", "day", "symbol", "win", "excess_peak", "pumped_excess",
            "btc_fwd", "q", "chain", "base"}
    feats = [c for c in df.columns
             if c not in skip and pd.api.types.is_numeric_dtype(df[c])]
    print(f"testing {len(feats)} features …")

    cand = candidates(df, feats, args.pairs)
    print(f"{len(cand)} candidate conditions\n")

    rows = []
    for lab, m in cand.items():
        m = m.fillna(False)
        n = int(m.sum())
        if n < args.min_n:
            continue
        s = df.loc[m, "Y"].mean() * 100
        m1, m2 = m & h1, m & h2
        e1 = (df.loc[m1, "Y"].mean() * 100 - b1) if m1.sum() >= 40 else np.nan
        e2 = (df.loc[m2, "Y"].mean() * 100 - b2) if m2.sum() >= 40 else np.nan
        rows.append({"condition": lab, "n": n, "score%": s,
                     "edge_pp": s - base, "edge_1h": e1, "edge_2h": e2,
                     "both_halves": bool(np.isfinite(e1) and np.isfinite(e2)
                                         and e1 > 0 and e2 > 0)})
    res = pd.DataFrame(rows).sort_values("edge_pp", ascending=False)
    res.to_csv(OUT_DIR / "experiment_sweep.csv", index=False)

    print("TOP 20 BY END-TO-END EDGE")
    print(res.head(20).to_string(index=False, float_format=lambda v: f"{v:,.2f}"))
    surv = res[res["both_halves"]]
    print(f"\n{len(surv)} of {len(res)} conditions positive in BOTH halves")
    if not surv.empty:
        print("\nTOP 10 THAT SURVIVE BOTH HALVES")
        print(surv.head(10).to_string(index=False,
                                      float_format=lambda v: f"{v:,.2f}"))
    print(f"\n-> {OUT_DIR / 'experiment_sweep.csv'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
