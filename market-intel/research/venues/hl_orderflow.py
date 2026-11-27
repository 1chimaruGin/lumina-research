#!/usr/bin/env python3
"""
Would the missing order-flow features actually help on hyperliquid?

    python research/venues/hl_orderflow.py

featurize.py:105-107 computes trade_usd_spike, trades_ratio and buy_share_spike
from binance kline fields, so they arrive 0% populated on hyperliquid -- four of
41 inputs blank on the only venue with positive EV. Before plumbing them into
the live path, measure whether they carry anything there. The pooled model finds
them useful on binance, but that is not evidence about this venue.

The captured hyperliquid trade feed (data/live_research/trades) covers Oct 10
onward: ts/symbol/side/price/qty from the 10th, plus buyer/seller/tid/hash from
the 12th. That is a week -- far too little to train on, enough to test whether
the signal exists.

The wallet columns are the part no other venue can offer. Binance publishes
aggregate taker volume; hyperliquid publishes both counterparties of every fill,
so "how many distinct wallets bought this spike" and "what share did the largest
take" are measurable here and nowhere else.
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import glob
import sqlite3
import warnings

import numpy as np
import pandas as pd
from scipy import stats

warnings.filterwarnings("ignore")
ROOT = _pl.Path(__file__).resolve().parents[2]
MIN = 60_000


def trades() -> pd.DataFrame:
    """Every captured hyperliquid trade. Parts written before Oct 12 lack the
    wallet columns, so they are added as NaN rather than dropping those days."""
    fs = sorted(glob.glob(str(ROOT / "data/live_research/trades/*/hyperliquid_*.parquet")))
    out = []
    for f in fs:
        d = pd.read_parquet(f)
        for c in ("buyer", "seller", "tid", "hash"):
            if c not in d.columns:
                d[c] = None
        out.append(d[["ts", "symbol", "side", "price", "qty", "buyer", "seller"]])
    d = pd.concat(out, ignore_index=True)
    d["usd"] = d.price.astype(float) * d.qty.astype(float)
    d["m"] = d.ts // MIN
    print(f"{len(d):,} trades, {d.symbol.nunique()} coins, "
          f"{pd.Timestamp(d.ts.min(), unit='ms'):%m-%d} .. "
          f"{pd.Timestamp(d.ts.max(), unit='ms'):%m-%d}, "
          f"wallets on {d.buyer.notna().mean()*100:.0f}%")
    return d


def feats(g: pd.DataFrame, prior: pd.DataFrame) -> dict:
    """Order-flow at the spike minute, plus the wallet view binance cannot give."""
    buy = g[g.side == "buy"]
    usd = g.usd.sum()
    n = len(g)
    pm = prior.m.nunique() or 1
    o = {
        # the three the pooled model wants and never gets here
        "of_buy_share": buy.usd.sum()/usd if usd > 0 else np.nan,
        "of_trade_usd": usd/n if n else np.nan,
        "of_trades_ratio": n/(len(prior)/pm) if len(prior) else np.nan,
        # shape of the flow
        "of_n_trades": float(n),
        "of_max_trade": g.usd.max()/usd if usd > 0 else np.nan,
        "of_p90_trade": g.usd.quantile(0.90) if n else np.nan,
        "of_buy_sell_imb": ((buy.usd.sum() - g[g.side == "sell"].usd.sum())/usd
                            if usd > 0 else np.nan),
    }
    if g.buyer.notna().any():                   # hyperliquid-only
        b = g[g.buyer.notna()]
        bb = b[b.side == "buy"]
        w = bb.groupby("buyer").usd.sum().sort_values(ascending=False)
        o.update({
            "w_n_buyers": float(bb.buyer.nunique()),
            "w_top_share": float(w.iloc[0]/w.sum()) if len(w) and w.sum() > 0 else np.nan,
            "w_top3_share": float(w.head(3).sum()/w.sum()) if len(w) and w.sum() > 0 else np.nan,
            "w_usd_per_buyer": float(bb.usd.sum()/bb.buyer.nunique()) if bb.buyer.nunique() else np.nan,
            "w_new_buyer_share": float(
                (~bb.buyer.isin(set(prior.buyer.dropna()))).mean()) if len(bb) else np.nan,
        })
    return o


def main() -> int:
    T = trades()
    c = sqlite3.connect(ROOT / "live" / "live.db")
    S = pd.read_sql("select symbol, ts, date, score_big, max_gain, min_draw, end_ret "
                    "from spikes where venue='hyperliquid' and final=1 "
                    "and max_gain is not null", c)
    S["m"] = S.ts // MIN
    lo, hi = T.m.min(), T.m.max()
    S = S[(S.m >= lo + 60) & (S.m <= hi)]
    print(f"{len(S)} finished hyperliquid spikes inside the capture window\n")
    if len(S) < 40:
        print("too few spikes overlap the capture to test anything.")
        return 0

    by_sym = {s: g for s, g in T.groupby("symbol")}
    rows = []
    for _, r in S.iterrows():
        g = by_sym.get(r.symbol)
        if g is None:
            continue
        spike = g[g.m == r.m]
        if spike.empty:
            continue
        prior = g[(g.m < r.m) & (g.m >= r.m - 60)]
        rows.append({"symbol": r.symbol, "ts": r.ts, "max_gain": r.max_gain,
                     "min_draw": r.min_draw, "end_ret": r.end_ret,
                     "score_big": r.score_big, **feats(spike, prior)})
    D = pd.DataFrame(rows)
    print(f"{len(D)} spikes matched to trade data "
          f"({len(D)/len(S)*100:.0f}% of the window)\n")
    if len(D) < 40:
        print("matched too few to test.")
        return 0

    D["win"] = (D.max_gain >= 0.10).astype(int)
    print(f"base rate +10%: {D.win.mean()*100:.1f}%   median peak {D.max_gain.median()*100:.2f}%\n")

    cols = [c for c in D.columns if c.startswith(("of_", "w_"))]
    print("=== does each feature separate winners? ===")
    print(f"  {'feature':<20}{'n':>6}{'spearman':>10}{'p':>9}{'win|top third':>15}{'win|bottom':>12}")
    res = []
    for f in cols:
        v = D[[f, "win", "max_gain"]].dropna()
        if len(v) < 40 or v[f].nunique() < 5:
            continue
        rho, p = stats.spearmanr(v[f], v.max_gain)
        q = v[f].quantile([1/3, 2/3]).values
        hi_ = v[v[f] >= q[1]].win.mean(); lo_ = v[v[f] <= q[0]].win.mean()
        res.append((f, len(v), rho, p, hi_, lo_))
    for f, n, rho, p, h, l in sorted(res, key=lambda x: -abs(x[2])):
        star = " *" if p < 0.05 else ""
        print(f"  {f:<20}{n:>6}{rho:>10.3f}{p:>9.3f}{h*100:>14.1f}%{l*100:>11.1f}%{star}")

    print(f"\n  ({sum(1 for r in res if r[3] < 0.05)} of {len(res)} at p<0.05; "
          f"Bonferroni threshold for {len(res)} tests is {0.05/max(len(res),1):.4f})")

    print("\n=== do they add to the score we already have? ===")
    from sklearn.ensemble import HistGradientBoostingRegressor
    from sklearn.metrics import roc_auc_score
    from sklearn.model_selection import KFold
    D2 = D.dropna(subset=["score_big"]).reset_index(drop=True)
    base_auc = roc_auc_score(D2.win, D2.score_big)
    print(f"  pooled score alone                         AUC {base_auc:.4f}")
    for name, fs in (("+ the 3 blanked order-flow feats",
                      ["of_buy_share", "of_trade_usd", "of_trades_ratio"]),
                     ("+ all order-flow", [c for c in cols if c.startswith("of_")]),
                     ("+ order-flow and wallet", cols)):
        use = [f for f in fs if f in D2 and D2[f].notna().mean() > 0.6]
        if not use:
            continue
        X = D2[["score_big"] + use].astype(float)
        p = np.zeros(len(D2))
        for tr, te in KFold(5, shuffle=True, random_state=0).split(X):
            m = HistGradientBoostingRegressor(max_depth=3, max_iter=200,
                                              learning_rate=0.05,
                                              min_samples_leaf=20, random_state=0)
            m.fit(X.iloc[tr], np.log1p(D2.max_gain.iloc[tr].clip(lower=0)))
            p[te] = m.predict(X.iloc[te])
        a = roc_auc_score(D2.win, p)
        print(f"  {name:<42} AUC {a:.4f}  ({a-base_auc:+.4f})  [{len(use)} feats]")
    print("\n  5-fold CV on one week. Treat a gain under ~0.03 as noise.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
