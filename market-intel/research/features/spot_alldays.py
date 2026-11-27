#!/usr/bin/env python3
"""
Compute spot features for EVERY coin-day. Memory-bounded and resumable.

    python spot_alldays.py

Spot is the strongest feature family found (+0.028 AUC), but it was only ever
computed at spike timestamps, so it covers 12% of the all-coin-day universe.
The all-days model beats the spike model on top-1 while nearly blind to it.

A first attempt at this was killed by the OS partway through: it held the full
277k-row frame alongside two full 1-minute histories per symbol and never let
the previous symbol's frames go. This version keeps only the small per-symbol
result, drops each history explicitly, and checkpoints to disk every 40 symbols
so an interrupted run resumes instead of restarting.
"""

from __future__ import annotations

import gc
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from vss import klines                                        # noqa: E402
from vss.config import DATA_DIR                               # noqa: E402

NEW = ["spot_qv_share", "spot_spike_ratio", "spot_perp_gap", "basis_bps",
       "spot_lead_1h", "spot_exists"]
CKPT = DATA_DIR / "spot_alldays_partial.parquet"

A = pd.read_parquet(DATA_DIR / "alldays_dataset.parquet",
                    columns=["symbol", "ts"])
have = set(klines.stored_symbols("spot"))
syms = sorted(A["symbol"].unique())
print(f"{len(A):,} candidates | {len(syms)} coins | spot store {len(have)}",
      flush=True)

done, parts = set(), []
if CKPT.exists():
    prev = pd.read_parquet(CKPT)
    parts.append(prev)
    done = set(prev["symbol"].unique())
    print(f"resuming: {len(done)} symbols already computed", flush=True)

for n, sym in enumerate(syms, 1):
    if sym in done:
        continue
    g = A[A["symbol"] == sym]
    out = pd.DataFrame({"symbol": sym, "ts": g["ts"].to_numpy()})
    for c in NEW:
        out[c] = 0.0 if c == "spot_exists" else np.nan
    if sym in have:
        try:
            s = klines.load("spot", sym)[["ts", "close", "quote_volume"]]
            p = klines.load("um", sym)[["ts", "close", "quote_volume"]]
        except Exception:                                      # noqa: BLE001
            s = p = None
        if s is not None and len(s) > 2000 and len(p) > 2000:
            TSs = s["ts"].to_numpy(); CLs = s["close"].to_numpy()
            QVs = s["quote_volume"].to_numpy(dtype=float)
            TSp = p["ts"].to_numpy(); CLp = p["close"].to_numpy()
            QVp = p["quote_volume"].to_numpy(dtype=float)
            del s, p
            col = {c: out[c].to_numpy(dtype=float).copy() for c in NEW}
            for k, ts0 in enumerate(out["ts"].to_numpy()):
                j = int(np.searchsorted(TSs, ts0))
                i = int(np.searchsorted(TSp, ts0))
                if j < 1500 or j >= len(TSs) or i < 1500 or i >= len(TSp):
                    continue
                if abs(int(TSs[j]) - int(ts0)) > 60_000:
                    continue
                col["spot_exists"][k] = 1.0
                sq, pq = QVs[j], QVp[i]
                bs = np.nanmean(QVs[j-1440:j]); bp = np.nanmean(QVp[i-1440:i])
                tot = sq + pq
                if tot > 0:
                    col["spot_qv_share"][k] = sq / tot
                rs = sq / bs if bs and bs > 0 else np.nan
                rp = pq / bp if bp and bp > 0 else np.nan
                col["spot_spike_ratio"][k] = rs
                if np.isfinite(rs) and np.isfinite(rp) and rs > 0 and rp > 0:
                    col["spot_perp_gap"][k] = np.log(rp / rs)
                if CLs[j] > 0:
                    col["basis_bps"][k] = (CLp[i] / CLs[j] - 1.0) * 10_000
                if bs and bs > 0:
                    col["spot_lead_1h"][k] = np.nansum(QVs[j-60:j]) / (bs * 60)
            for c in NEW:
                out[c] = col[c]
            del TSs, CLs, QVs, TSp, CLp, QVp, col
    parts.append(out)
    del g
    gc.collect()
    if n % 40 == 0:
        pd.concat(parts).to_parquet(CKPT, index=False)
        matched = sum(int(p["spot_exists"].sum()) for p in parts)
        print(f"  {n}/{len(syms)} symbols | spot matched {matched:,} rows "
              f"| checkpointed", flush=True)

R = pd.concat(parts).drop_duplicates(subset=["symbol", "ts"])
R.to_parquet(CKPT, index=False)
print(f"\ncomputed for {R['symbol'].nunique()} coins, {len(R):,} rows")

full = pd.read_parquet(DATA_DIR / "alldays_dataset.parquet")
full = full.drop(columns=[c for c in NEW if c in full.columns])
full = full.merge(R, on=["symbol", "ts"], how="left")
full["spot_exists"] = full.groupby("symbol")["spot_exists"].transform("max")
full["spot_exists"] = full["spot_exists"].fillna(0.0)
full.to_parquet(DATA_DIR / "alldays_dataset.parquet", index=False)
cov = full[NEW[:-1]].notna().any(axis=1).mean() * 100
print(f"continuous spot features cover {cov:.1f}% of rows "
      f"(was 12%)")
print(f"spot_exists=1 on {full['spot_exists'].mean()*100:.1f}% of rows")
print(f"pump rate: no spot {full[full.spot_exists==0]['Y'].mean()*100:.2f}%  |  "
      f"has spot {full[full.spot_exists==1]['Y'].mean()*100:.2f}%")
print(f"-> {DATA_DIR / 'alldays_dataset.parquet'}")
