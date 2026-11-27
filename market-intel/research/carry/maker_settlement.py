#!/usr/bin/env python3
"""
§4.40 Maker execution on the post-settlement drift, simulated on Binance aggTrades (trade-through fills).
Kill criteria: RESEARCH.md §4.40.

    python research/carry/maker_settlement.py
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))

import json, os

import numpy as np
import pandas as pd

from settlement_snipe import boot
from vss.config import DATA_DIR, OUT_DIR

MAKER, TAKER, SLIP = 0.0002, 0.0005, 0.0010
S, MINUTE = 1000, 60_000
AGG = DATA_DIR / "aggtrades" / "um"
DEV0, DEV1 = "2025-03", "2026-10"


def load(sym, day):
    fs = [AGG / sym / f"{d}.parquet" for d in (day, (pd.Timestamp(day) + pd.Timedelta(days=1)).strftime("%Y-%m-%d"))]
    fs = [f for f in fs if f.exists()]
    x = pd.concat([pd.read_parquet(f, columns=["price", "transact_time", "is_buyer_maker"]) for f in fs])
    return x.transact_time.to_numpy(), x.price.to_numpy(float), x.is_buyer_maker.to_numpy(bool)


def sim(t, p, ibm, T, side):
    tp = T + 60*S; tx = T + 30*MINUTE
    i0 = np.searchsorted(t, tp, "right")
    if i0 == 0 or i0 >= len(t):
        return None
    pre = slice(max(0, i0 - 5000), i0)
    touch = ibm[pre] if side > 0 else ~ibm[pre]              # long rests at the bid (seller-initiated prints)
    if not touch.any():
        return None
    L = p[pre][np.flatnonzero(touch)[-1]]
    ref_in = p[i0]
    ix = np.searchsorted(t, tx, "right")
    if ix >= len(t):
        return None
    ref_out = p[ix]
    ref = side*(ref_out/ref_in - 1) - 2*TAKER - 2*SLIP
    gross = side*(ref_out/ref_in - 1)
    w = slice(i0, np.searchsorted(t, tp + 300*S, "right"))
    thr = (p[w] < L) if side > 0 else (p[w] > L)
    out = {"ref": ref, "gross": gross, "filled": bool(thr.any()), "maker": 0.0, "exit_maker": np.nan}
    if not out["filled"]:
        return out
    # maker exit at the opposite touch at T+30m
    pre2 = slice(max(0, ix - 5000), ix)
    touch2 = ~ibm[pre2] if side > 0 else ibm[pre2]
    j1 = np.searchsorted(t, tx + 300*S, "right")
    if touch2.any():
        X = p[pre2][np.flatnonzero(touch2)[-1]]
        w2 = slice(ix, j1)
        thr2 = (p[w2] > X) if side > 0 else (p[w2] < X)
        if thr2.any():
            out["maker"] = side*(X/L - 1) - 2*MAKER; out["exit_maker"] = 1.0
            return out
    if j1 >= len(t):
        return None
    out["maker"] = side*(p[j1]*(1 - side*SLIP)/L - 1) - MAKER - TAKER; out["exit_maker"] = 0.0
    return out


def main() -> int:
    X = pd.read_parquet(OUT_DIR / "post_settlement_rows.parquet")
    X = X[X.rate.abs() >= 0.001].copy()
    X["date"] = pd.to_datetime(X["T"], unit="ms").dt.strftime("%Y-%m-%d")
    have = {(s, f[:-8]) for s in os.listdir(AGG) for f in os.listdir(AGG / s)}
    X = X[[(s, d) in have for s, d in zip(X.symbol, X.date)]]
    print(f"{len(X):,} settlements with aggTrades", flush=True)
    rows = []
    for (sym, day), g in X.groupby(["symbol", "date"]):
        t, p, ibm = load(sym, day)
        o = np.argsort(t, kind="stable"); t, p, ibm = t[o], p[o], ibm[o]
        for r in g.itertuples():
            res = sim(t, p, ibm, int(r.T), int(np.sign(r.rate)))
            if res:
                rows.append({"symbol": sym, "T": r.T, "month": r.month, "day": r.day, **res})
    R = pd.DataFrame(rows)
    R.to_parquet(OUT_DIR / "maker_settlement_rows.parquet", index=False)
    D = R[(R.month >= DEV0) & (R.month < DEV1)].copy()
    res = {}
    def rep(x, day, yr, lab):
        lo, hi = boot(x, day); ys = pd.Series(x).groupby(yr).mean()
        print(f"  {lab:<44} n {len(x):>5}  mean {x.mean()*100:+.3f}% [{lo*100:+.3f},{hi*100:+.3f}]  win {np.mean(x > 0)*100:.0f}%  "
              + " ".join(f"{a} {b*100:+.3f}%" for a, b in ys.items()), flush=True)
        return {"n": len(x), "mean": float(x.mean()), "lo": float(lo), "hi": float(hi), "years": ys.to_dict()}
    yr = D.month.str[:4].to_numpy(); dd = D.day.to_numpy()
    print(f"\ndev signals {len(D):,}; entry fill rate {D.filled.mean()*100:.0f}%; maker exit share of fills {D[D.filled].exit_maker.mean()*100:.0f}%")
    res["ref_taker"] = rep(D.ref.to_numpy(), dd, yr, "taker in/out (reference)")
    res["gross"] = rep(D.gross.to_numpy(), dd, yr, "gross drift (no costs)")
    res["maker_signal"] = rep(D.maker.to_numpy(), dd, yr, "MAKER per signal (unfilled = 0) PRIMARY")
    F = D[D.filled]
    res["maker_fill"] = rep(F.maker.to_numpy(), F.day.to_numpy(), F.month.str[:4].to_numpy(), "maker per fill")
    res["sel_filled"] = rep(F.gross.to_numpy(), F.day.to_numpy(), F.month.str[:4].to_numpy(), "gross drift on FILLED signals")
    U = D[~D.filled]
    res["sel_unfilled"] = rep(U.gross.to_numpy(), U.day.to_numpy(), U.month.str[:4].to_numpy(), "gross drift on UNFILLED signals")
    p = res["maker_signal"]; f = res["maker_fill"]
    passed = bool(p["lo"] > 0 and f["mean"] > 0 and all(v > 0 for v in p["years"].values()))
    print("\nVERDICT (maker, dev):", "PASS" if passed else "FAIL")
    res["pass"] = passed
    (OUT_DIR / "maker_settlement.json").write_text(json.dumps(res, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
