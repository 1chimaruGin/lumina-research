#!/usr/bin/env python3
"""
§4.23 / §4.27b Post-spike on-chain flow (whales, swarms, exchange hubs) at checkpoints after a pool spike.

    python research/onchain/post_flow.py

Windows: [ts - 44 h, ts + 4 h] fetched by fetch_pool_window.py (cache tag al_<ts+4h>_2.0d). Baseline =
[ts - 44 h, ts - 4 h] (40 h). Features over (ts, ts + t], t in {30, 60, 120, 240} min, all label-free:
transfers/hour and amount/hour log ratios vs baseline, top-5 senders' share, unique senders/hour ratio,
holders distributing (senders who received in the baseline), whales distributing (top-5 baseline net
receivers), new receivers/hour ratio (swarm), hub inflow share (hubs = baseline receivers with >= 20
distinct senders). Outcome: forward return from the close at ts + t to the 24 h close; rows already resolved
by a +-15% touch of the entry before t are dropped. Walk-forward GBM by month (>= 6 months training),
price-only vs price + chain, out-of-fold Spearman, day-block bootstrap. Kill: RESEARCH.md §4.23.
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1] / "features"))

import json

import numpy as np
import pandas as pd
from scipy.stats import spearmanr

from live.common import MIN
from vss import chain, klines
from vss.config import OUT_DIR
from whale_crowd_t30 import wf, DAY

H = 3600
CHECK = (60, 30, 120, 240)
PRICE = ["ret_t", "max_t", "min_t", "vol_t"]
CHAIN = ["lr_tx", "lr_amt", "top5_send", "lr_senders", "holder_dist", "whale_dist", "lr_newrecv", "hub_in"]


def lr(a: float, b: float) -> float:
    return float(np.log((a + 1e-3)/(b + 1e-3)))


def chain_feats(tx: pd.DataFrame, s: int, t_min: int) -> dict | None:
    base = tx[(tx.timeStamp >= s - 44*H) & (tx.timeStamp < s - 4*H)]
    post = tx[(tx.timeStamp > s) & (tx.timeStamp <= s + t_min*60)]
    if len(base) < 20:
        return None
    th = t_min/60
    amt = post.amount.sum()
    recv_base = base.groupby("to").amount.sum()
    holders = set(recv_base.index)
    whales = set(recv_base.sub(base.groupby("from").amount.sum(), fill_value=0).nlargest(5).index)
    hubs = set(base.groupby("to")["from"].nunique().loc[lambda x: x >= 20].index)
    sent = post.groupby("from").amount.sum()
    return {"lr_tx": lr(len(post)/th, len(base)/40), "lr_amt": lr(amt/th, base.amount.sum()/40),
            "top5_send": sent.nlargest(5).sum()/amt if amt > 0 else 0.0,
            "lr_senders": lr(post["from"].nunique()/th, base["from"].nunique()/40),
            "holder_dist": sent[sent.index.isin(holders)].sum()/amt if amt > 0 else 0.0,
            "whale_dist": sent[sent.index.isin(whales)].sum()/amt if amt > 0 else 0.0,
            "lr_newrecv": lr(post.loc[~post.to.isin(holders), "to"].nunique()/th, base.to.nunique()/40),
            "hub_in": post.loc[post.to.isin(hubs), "amount"].sum()/amt if amt > 0 else 0.0}


def build() -> pd.DataFrame:
    f = OUT_DIR / "post_flow_rows.parquet"
    if f.exists():
        return pd.read_parquet(f)
    R = pd.read_parquet(OUT_DIR / "direction_rows.parquet")
    R = R[(R.pct_m >= 0.85) & R.lres.notna() & (R.month >= "2025-03")].reset_index(drop=True)
    reach = chain.alchemy_reachable(chain.load_contracts())
    out = []
    for sym, g in R.groupby("symbol"):
        base = sym.removesuffix("USDT")
        base = base[4:] if base.startswith("1000") else base
        if base not in reach:
            continue
        plat, con = reach[base]
        d = klines.load("um", sym)
        t = d.ts.to_numpy(); h = d.high.to_numpy(float); l = d.low.to_numpy(float); c = d.close.to_numpy(float)
        for r in g.itertuples():
            p = chain.cache_path(plat, con, f"al_{int((r.ts + 4*H*1000)/1000)}_2.0d")
            if not p.exists():
                continue
            tx = pd.read_parquet(p)
            if tx.empty:
                continue
            tx = tx.assign(timeStamp=tx.timeStamp.astype(np.int64), amount=tx.amount.astype(float))
            i = int(np.searchsorted(t, r.ts)); e = int(np.searchsorted(t, r.ts + DAY - MIN))
            if e >= len(t) or t[i] != r.ts or t[e] != r.ts + DAY - MIN:
                continue
            E = (h[i+1] + l[i+1])/2; s = int(r.ts // 1000)
            for tm in CHECK:
                k = int(np.searchsorted(t, r.ts + (tm - 1)*MIN))
                if t[k] != r.ts + (tm - 1)*MIN:
                    continue
                seg = slice(i + 2, k + 1)
                if (h[seg].max()/E - 1 >= 0.15) or (l[seg].min()/E - 1 <= -0.15):
                    continue                                       # already resolved: no longer a decision
                cf = chain_feats(tx, s, tm)
                if cf is None:
                    continue
                ref = c[i]
                out.append({"symbol": sym, "ts": r.ts, "month": r.month, "t": tm,
                            "ret_t": c[k]/ref - 1, "max_t": h[i+1:k+1].max()/ref - 1, "min_t": l[i+1:k+1].min()/ref - 1,
                            "vol_t": float(np.std(np.diff(np.log(c[i:k+1])))), "fwd": c[e]/c[k] - 1, **cf})
    D = pd.DataFrame(out).sort_values(["t", "ts"]).reset_index(drop=True)
    D.to_parquet(f, index=False)
    return D


def judge(D: pd.DataFrame, tm: int) -> dict:
    X = D[D.t == tm].reset_index(drop=True)
    p0, p1, pc = wf(X, PRICE), wf(X, PRICE + CHAIN), wf(X, CHAIN)
    m = ~np.isnan(p0); y = X.fwd.to_numpy()[m]; g = (X.ts.to_numpy() // DAY)[m]
    r = {k: spearmanr(p[m], y).correlation for k, p in (("price", p0), ("price+chain", p1), ("chain", pc))}
    rng = np.random.default_rng(0); days = np.unique(g); idx = {d: np.flatnonzero(g == d) for d in days}; diffs = []; comb = []
    for _ in range(2000):
        s = np.concatenate([idx[d] for d in rng.choice(days, len(days))])
        a = spearmanr(p1[m][s], y[s]).correlation; b = spearmanr(p0[m][s], y[s]).correlation
        diffs.append(a - b); comb.append(a)
    lo, hi = np.percentile(diffs, [2.5, 97.5]); clo = np.percentile(comb, 2.5)
    print(f"  t={tm:>3} min  rows {len(X):,} (scored {int(m.sum()):,})  Spearman price {r['price']:+.3f}  price+chain {r['price+chain']:+.3f}  "
          f"chain-only {r['chain']:+.3f}  delta {r['price+chain'] - r['price']:+.3f} [{lo:+.3f},{hi:+.3f}]  combined lb {clo:+.3f}")
    return {"rows": int(len(X)), "scored": int(m.sum()), **{f"rho_{k}": v for k, v in r.items()}, "delta_lo": lo, "delta_hi": hi, "comb_lo": clo}


def main() -> int:
    D = build()
    D = D[D.month <= "2026-09"]                      # dev decides; Oct-Nov reported separately below
    print(f"{D[D.t == 60].shape[0]:,} dev rows at t=60 ({D.month.min()} -> {D.month.max()})")
    res = {tm: judge(D, tm) for tm in CHECK}
    p = res[60]
    passed = bool(p["rows"] >= 400 and p["rho_price+chain"] - p["rho_price"] >= 0.03 and p["delta_lo"] > 0 and p["comb_lo"] > 0)
    print("VERDICT (t = 60):", "PASS (gate)" if passed else "FAIL")
    X = D[D.t == 60]
    for k in CHAIN:
        q = pd.qcut(X[k].rank(method="first"), 5, labels=False)
        print(f"  {k:<12} fwd by quintile: " + " ".join(f"{X.fwd[q == i].mean()*100:+.2f}%" for i in range(5)))
    json.dump({"checkpoints": res, "pass": passed}, open(OUT_DIR / "post_flow.json", "w"), indent=1, default=float)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
