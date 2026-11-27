#!/usr/bin/env python3
"""
§4.34 data + evaluation for the deep model on raw minute candles.

    python research/deep/seq_data.py prep     # build out/seq_spikes.npz (main venv)
    .venv-dl/bin/python research/deep/seq_train.py
    python research/deep/seq_data.py eval     # judge out/seq_pred.npz (main venv)
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1] / "data"))
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1] / "exit_path"))

import json

import numpy as np
import pandas as pd

from causal_pct import ALL
from live.common import MIN
from per_token_exits import DEV0, DEV1, HOLD1, all_paths, judge, trail, boot, DAY
from vss import klines
from vss.config import OUT_DIR

SEQ = 361


def prep() -> None:
    R = pd.read_parquet(OUT_DIR / "direction_rows.parquet").sort_values("ts").reset_index(drop=True)
    H, L, C = all_paths(R)
    ok = np.isfinite(H).all(1) & np.isfinite(L).all(1) & np.isfinite(C).all(1)
    H, L, C = np.nan_to_num(H), np.nan_to_num(L), np.nan_to_num(C)
    yl = np.where(ok, trail(H, L, C, 0.15, 0.15)[0], np.nan)
    ys = np.where(ok, trail(-L, -H, -C, 0.15, 0.15)[0], np.nan)
    btc = klines.load("um", "BTCUSDT").set_index("ts").close.astype(float)
    X = np.zeros((len(R), 6, SEQ), np.float32); have = np.zeros(len(R), bool)
    for n, (sym, g) in enumerate(R.groupby("symbol")):
        d = klines.load("um", sym)
        t = d.ts.to_numpy(); o = d.open.to_numpy(float); h = d.high.to_numpy(float); l = d.low.to_numpy(float); c = d.close.to_numpy(float)
        qv = d.quote_volume.to_numpy(float); tb = d.taker_buy_quote.to_numpy(float); tr = d.trades.to_numpy(float)
        for idx, ts in zip(g.index, g.ts):
            i = int(np.searchsorted(t, ts))
            if i >= len(t) or t[i] != ts or i < SEQ or t[i] - t[i-SEQ] != SEQ*MIN:
                continue
            s = slice(i - SEQ + 1, i + 1); p = slice(i - SEQ, i)
            r = np.log(c[s]/c[p]); rg = (h[s] - l[s])/c[p]
            mq = np.median(qv[s]) + 1; mt = np.median(tr[s]) + 1
            b = btc.reindex(t[i-SEQ:i+1]).to_numpy()
            br = np.diff(np.log(b)) if np.isfinite(b).all() else np.zeros(SEQ)
            X[idx] = np.stack([np.clip(r*100, -20, 20), np.clip(rg*100, 0, 30), np.clip(np.log((qv[s] + 1)/mq), -6, 6),
                               np.where(qv[s] > 0, tb[s]/np.maximum(qv[s], 1e-9), 0.5) - 0.5, np.clip(np.log((tr[s] + 1)/mt), -6, 6),
                               np.clip(br*100, -10, 10)]).astype(np.float32)
            have[idx] = True
        if n % 100 == 0:
            print(f"  seq {n} symbols", flush=True)
    S = R[ALL + ["pct_m"]].astype(float).to_numpy(np.float32)
    np.savez_compressed(OUT_DIR / "seq_spikes.npz", X=X, S=S, y=np.stack([yl, ys], 1).astype(np.float32), ok=ok & have,
                        ts=R.ts.to_numpy(), month=R.month.to_numpy().astype(str), pct=R.pct_m.to_numpy(float))
    print(f"saved {int((ok & have).sum()):,} usable spikes of {len(R):,}")


def evaluate() -> None:
    R = pd.read_parquet(OUT_DIR / "direction_rows.parquet").sort_values("ts").reset_index(drop=True)
    H, L, C = all_paths(R)
    ok = np.isfinite(H).all(1) & np.isfinite(L).all(1) & np.isfinite(C).all(1)
    H, L, C = np.nan_to_num(H), np.nan_to_num(L), np.nan_to_num(C)
    lt = trail(H, L, C, 0.15, 0.15); st = trail(-L, -H, -C, 0.15, 0.15)
    z = np.load(OUT_DIR / "seq_pred.npz")
    t = pd.to_datetime(R.ts, unit="ms", utc=True)
    base = ok & R.lres.notna().to_numpy() & (R.month >= DEV0).to_numpy()
    sets = {"DEV pool A": base & (R.pct_m >= 0.85).to_numpy() & (t < DEV1).to_numpy(),
            "DEV band 0.50-0.85": base & (R.pct_m >= 0.5).to_numpy() & (R.pct_m < 0.85).to_numpy() & (t < DEV1).to_numpy(),
            "OCT-NOV pool A": base & (R.pct_m >= 0.85).to_numpy() & (t >= DEV1).to_numpy() & (t < HOLD1).to_numpy()}
    res = {}
    for model in ("deep", "gbm", "stack"):
        P = z[model]
        has = np.isfinite(P).all(1)
        side_long = P[:, 0] >= P[:, 1]
        A = [np.where(side_long, lt[j], st[j]) for j in range(3)]
        print(f"\n=== {model}: side = higher predicted trail-15 payoff ===")
        for lab, m in sets.items():
            m = m & has
            res[f"{model} {lab}"] = judge(R, f"{lab} ({np.mean(~side_long[m])*100:.0f}% short)", *A, lt[0], m)
        m = sets["DEV pool A"] & has
        from scipy.stats import spearmanr
        dlt = (lt[0] - st[0])[m]
        print(f"  Spearman(pred long-short, actual long-short) on dev pool {spearmanr(P[m, 0] - P[m, 1], dlt).correlation:+.3f}")
    p, b = res["deep DEV pool A"], res["deep DEV band 0.50-0.85"]
    passed = bool(p["lo"] > 0 and p["vsT15"] >= 0.005 and p["vsT15_lo"] > 0 and b["ev"] > 0 and b["lo"] > 0)
    print("\nVERDICT (deep, dev):", "PASS" if passed else "FAIL")
    res["pass"] = passed
    (OUT_DIR / "seq_eval.json").write_text(json.dumps(res, indent=1, default=float))


if __name__ == "__main__":
    {"prep": prep, "eval": evaluate}[_sys.argv[1]]()
