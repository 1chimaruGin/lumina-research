#!/usr/bin/env python3
"""
Deeper spike-sequence shape — the natural extension of what just worked.

    python sequence_depth.py

Counting spikes in a window turned out to be the strongest single idea in the
project (4+ spikes with flat price: 27.0% vs a 14.5% base). But a count throws
away the shape: four spikes tightening over two days is a different object from
four spread across a fortnight, and neither is captured by the number 4.

What gets built, all from prior spikes of the same symbol only:

  gap_mean / gap_last      spacing between spikes, and whether the latest gap
                           is shorter than usual (a cluster tightening)
  gap_trend                intervals shrinking (<1) or stretching (>1)
  qv_trend                 spike volume accelerating across the cluster
  qv_max_ratio             is this the biggest spike of the cluster so far
  px_vs_spike_vwap         current price against the volume-weighted average
                           price of the cluster's spikes — below 1 means the
                           coin is being re-offered cheaper than the spikes
                           happened, which is the "dip after spikes" idea made
                           precise
  px_range_in_cluster      how much price actually travelled during the cluster
  cluster_age_d            days since the cluster began

`px_vs_spike_vwap` is the one to watch: it separates "spiked repeatedly and
still cheap" from "spiked repeatedly and already ran", which the flat-price
filter only approximated.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from vss.config import DATA_DIR                           # noqa: E402


def build(df: pd.DataFrame) -> pd.DataFrame:
    df = df.sort_values(["symbol", "ts"]).reset_index(drop=True)
    out = []
    for sym, g in df.groupby("symbol", sort=False):
        ts = g["ts"].to_numpy(dtype=np.int64)
        qv = g["spike_qv"].to_numpy(dtype=float)
        px = g["entry"].to_numpy(dtype=float)
        for i in range(len(g)):
            t = ts[i]
            m = (ts >= t - 7 * 86_400_000) & (ts < t)      # prior 7d, strictly before
            rec = g.iloc[i].to_dict()
            n = int(m.sum())
            if n >= 2:
                pts = ts[m]
                gaps = np.diff(np.append(pts, t)) / 86_400_000.0
                rec["gap_mean"] = float(gaps.mean())
                rec["gap_last"] = float(gaps[-1])
                rec["gap_trend"] = (float(gaps[-1] / gaps.mean())
                                    if gaps.mean() > 0 else np.nan)
                q = qv[m]
                rec["qv_trend"] = float(qv[i] / np.median(q)) if np.median(q) > 0 else np.nan
                rec["qv_max_ratio"] = float(qv[i] / q.max()) if q.max() > 0 else np.nan
                p, w = px[m], q
                vwap = float((p * w).sum() / w.sum()) if w.sum() > 0 else np.nan
                rec["px_vs_spike_vwap"] = (float(px[i] / vwap)
                                           if np.isfinite(vwap) and vwap > 0 else np.nan)
                rec["px_range_in_cluster"] = (float(p.max() / p.min() - 1.0)
                                              if p.min() > 0 else np.nan)
                rec["cluster_age_d"] = float((t - pts[0]) / 86_400_000.0)
            else:
                for k in ("gap_mean", "gap_last", "gap_trend", "qv_trend",
                          "qv_max_ratio", "px_vs_spike_vwap",
                          "px_range_in_cluster", "cluster_age_d"):
                    rec[k] = np.nan
            out.append(rec)
    return pd.DataFrame(out)


def sweep(df: pd.DataFrame) -> None:
    base = df["pumped"].mean() * 100
    print(f"base rate {base:.1f}%   n={len(df):,}\n")

    def row(lab, m):
        if m.sum() < 60:
            print(f"  {lab:<52} {int(m.sum()):>6}  (too few)")
            return None
        p = df.loc[m, "pumped"].mean() * 100
        print(f"  {lab:<52} {int(m.sum()):>6} {p:>7.1f}% {p/base:>7.2f}x")
        return p

    s = df["n_spikes_7d"]
    print("REFERENCE")
    row("4+ spikes", s >= 4)
    row("4+ spikes + |ret since cluster| < 10%",
        (s >= 4) & (df["ret_since_first_spike"].abs() < 0.10))

    print("\nPRICE vs SPIKE VWAP  (below 1 = cheaper than where it spiked)")
    v = df["px_vs_spike_vwap"]
    for lo, hi, lab in ((0, 0.85, "< 0.85"), (0.85, 0.95, "0.85-0.95"),
                        (0.95, 1.05, "0.95-1.05 (flat)"), (1.05, 1.20, "1.05-1.20"),
                        (1.20, 99, "> 1.20 (already ran)")):
        row(f"4+ spikes + px/vwap {lab}", (s >= 4) & (v >= lo) & (v < hi))

    print("\nCLUSTER TIGHTENING  (gap_trend < 1 = intervals shrinking)")
    gt = df["gap_trend"]
    row("4+ spikes + gap_trend < 0.5 (accelerating)", (s >= 4) & (gt < 0.5))
    row("4+ spikes + gap_trend 0.5-1.0", (s >= 4) & (gt >= 0.5) & (gt < 1.0))
    row("4+ spikes + gap_trend > 1.5 (decaying)", (s >= 4) & (gt > 1.5))

    print("\nVOLUME TRAJECTORY")
    qt = df["qv_trend"]
    row("4+ spikes + this spike biggest yet", (s >= 4) & (df["qv_max_ratio"] >= 1.0))
    row("4+ spikes + qv_trend > 2 (accelerating)", (s >= 4) & (qt > 2))
    row("4+ spikes + qv_trend < 1 (fading)", (s >= 4) & (qt < 1))

    print("\nBEST COMBINATIONS")
    best = [
        ("4+ spikes + px/vwap<0.95 + accelerating gaps",
         (s >= 4) & (v < 0.95) & (gt < 1.0)),
        ("4+ spikes + px/vwap<0.95 + biggest spike yet",
         (s >= 4) & (v < 0.95) & (df["qv_max_ratio"] >= 1.0)),
        ("6+ spikes + px/vwap<1.0",
         (s >= 6) & (v < 1.0)),
        ("4+ spikes + px/vwap 0.9-1.05 + qv_trend>1.5",
         (s >= 4) & (v >= 0.90) & (v < 1.05) & (qt > 1.5)),
    ]
    for lab, m in best:
        row(lab, m)


def main() -> int:
    src = DATA_DIR / "ml_dataset_seq.parquet"
    if not src.exists():
        sys.exit("run sequence_features.py first")
    df = pd.read_parquet(src)
    print(f"{len(df):,} rows in, adding depth features …\n")
    df = build(df)
    out = DATA_DIR / "ml_dataset_depth.parquet"
    df.to_parquet(out, index=False)
    sweep(df)
    print(f"\n-> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
