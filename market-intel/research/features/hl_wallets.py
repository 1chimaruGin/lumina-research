#!/usr/bin/env python3
"""
§4.27a Hyperliquid wallet features (whales, swarms, smart money) at t = 30 min after a spike.

    python research/features/hl_wallets.py

Wallet trades: out/hl_wallet_trades.parquet (every recorded Hyperliquid fill with buyer and seller, since
2026-10-12). Rows: Hyperliquid-venue spikes (live DB) and Binance spikes (§4.19 rows) since then, with >= 20
Hyperliquid fills in (ts, ts + 30 min]. Outcome: forward return from the close at ts + 30 min to ts + 24 h on
the spike's own venue bars. Test: 5-fold CV grouped by day, price-only vs price + wallets (one month, one
regime, so no walk-forward). Kill criteria: RESEARCH.md §4.27a.
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import json
import sqlite3
import warnings

import numpy as np
import pandas as pd
from scipy.stats import spearmanr
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.model_selection import GroupKFold

from live.common import DB_PATH, MIN
from vss import klines
from vss.config import OUT_DIR

warnings.filterwarnings("ignore")
T30, DAY = 30*MIN, 86_400_000
PRICE = ["ret_t", "max_t", "min_t", "vol_t"]
WALLET = ["n_tr", "n_buyw", "n_sellw", "lr_wallets", "fresh_buy", "top5_buy", "top5_sell", "max_net", "taker_buy", "smart_net"]
PARAMS = dict(max_depth=3, max_iter=200, learning_rate=0.04, min_samples_leaf=20, l2_regularization=1.0, random_state=0)


def rows(T0: int) -> pd.DataFrame:
    c = sqlite3.connect(DB_PATH)
    hl = pd.read_sql("select symbol, ts from spikes where venue='hyperliquid' and ts >= ?", c, params=(T0,))
    hl["venue"] = "hyperliquid"; hl["coin"] = hl.symbol; hl["market"] = "hyperliquid"
    bn = pd.read_parquet(OUT_DIR / "direction_rows.parquet", columns=["symbol", "ts"])
    bn = bn[bn.ts >= T0].copy(); bn["venue"] = "binance"; bn["market"] = "um"
    base = bn.symbol.str.replace("USDT$", "", regex=True)
    bn["coin"] = np.where(base.str.startswith("1000"), "k" + base.str[4:], base)
    return pd.concat([hl, bn], ignore_index=True).sort_values("ts").reset_index(drop=True)


def outcomes(R: pd.DataFrame) -> pd.DataFrame:
    for k in PRICE + ["fwd", "dump_first"]:
        R[k] = np.nan
    for (mkt, sym), g in R.groupby(["market", "symbol"]):
        d = klines.load(mkt, sym)
        if d is None or d.empty:
            continue
        t = d.ts.to_numpy(); h = d.high.to_numpy(float); l = d.low.to_numpy(float); c = d.close.to_numpy(float)
        for idx, ts in zip(g.index, g.ts):
            i = int(np.searchsorted(t, ts)); k = int(np.searchsorted(t, ts + 29*MIN)); e = int(np.searchsorted(t, ts + DAY - MIN))
            if e >= len(t) or t[i] != ts or t[k] != ts + 29*MIN or t[e] != ts + DAY - MIN:
                continue
            ref, p = c[i], c[k]
            seg = slice(i + 1, k + 1)
            R.at[idx, "ret_t"] = p/ref - 1; R.at[idx, "max_t"] = h[seg].max()/ref - 1; R.at[idx, "min_t"] = l[seg].min()/ref - 1
            R.at[idx, "vol_t"] = float(np.std(np.diff(np.log(c[i:k+1])))) if k > i + 2 else np.nan
            R.at[idx, "fwd"] = c[e]/p - 1
            fh, fl = h[k+1:e+1]/p - 1, l[k+1:e+1]/p - 1
            up = np.flatnonzero(fh >= 0.10); dn = np.flatnonzero(fl <= -0.10)
            R.at[idx, "dump_first"] = float(len(dn) > 0 and (len(up) == 0 or dn[0] <= up[0]))
    return R


def wallet_features(R: pd.DataFrame, W: pd.DataFrame) -> pd.DataFrame:
    W = W.sort_values("ts"); W["usd"] = W.price*W.qty
    by = {s: g for s, g in W.groupby("symbol")}
    first_seen = pd.concat([W[["ts", "buyer"]].rename(columns={"buyer": "w"}), W[["ts", "seller"]].rename(columns={"seller": "w"})]).groupby("w").ts.min()
    hist: list[tuple[int, dict]] = []                # (resolve time, {wallet: net usd}, fwd) of earlier spikes
    for k in WALLET:
        R[k] = np.nan
    stats: dict[str, list[float]] = {}               # wallet -> forward returns after its net-buy spikes (resolved)
    pending: list[tuple[int, dict, float]] = []
    for idx, r in R.iterrows():
        while pending and pending[0][0] <= r.ts:     # spikes resolved (ts + 24 h) before this one: credit their wallets
            _, net, f = pending.pop(0)
            if np.isfinite(f):
                for w, v in net.items():
                    if v > 0:
                        stats.setdefault(w, []).append(f)
        g = by.get(r.coin)
        if g is None:
            continue
        x = g[(g.ts > r.ts) & (g.ts <= r.ts + T30)]
        if len(x) < 20:
            continue
        buy = x.groupby("buyer").usd.sum(); sell = x.groupby("seller").usd.sum()
        net = buy.sub(sell, fill_value=0.0)
        tot = x.usd.sum()
        smart = [w for w, v in stats.items() if len(v) >= 2 and np.mean(v) > 0]
        R.at[idx, "n_tr"] = len(x)
        R.at[idx, "n_buyw"] = len(buy); R.at[idx, "n_sellw"] = len(sell)
        R.at[idx, "lr_wallets"] = np.log((len(buy) + 1)/(len(sell) + 1))
        R.at[idx, "fresh_buy"] = float(np.mean(first_seen.reindex(buy.index).to_numpy() > r.ts))
        R.at[idx, "top5_buy"] = buy.nlargest(5).sum()/max(buy.sum(), 1e-9)
        R.at[idx, "top5_sell"] = sell.nlargest(5).sum()/max(sell.sum(), 1e-9)
        R.at[idx, "max_net"] = net.abs().max()/max(tot, 1e-9) * np.sign(net.loc[net.abs().idxmax()])
        R.at[idx, "taker_buy"] = x.usd[x.side == "buy"].sum()/max(tot, 1e-9)
        R.at[idx, "smart_net"] = net.reindex(smart).fillna(0).sum()/max(tot, 1e-9) if smart else 0.0
        pending.append((int(r.ts + DAY), net.to_dict(), float(r.fwd) if pd.notna(r.fwd) else np.nan))
        pending.sort(key=lambda z: z[0])
    return R


def cv_pred(X, y, groups):
    oof = np.full(len(y), np.nan)
    for tr, te in GroupKFold(5).split(X, y, groups):
        m = HistGradientBoostingRegressor(**PARAMS).fit(X[tr], y[tr]); oof[te] = m.predict(X[te])
    return oof


def main() -> int:
    W = pd.read_parquet(OUT_DIR / "hl_wallet_trades.parquet")
    T0 = int(W.ts.min())
    R = rows(T0)
    print(f"{len(R):,} spikes since {pd.to_datetime(T0, unit='ms')} (hl {int((R.venue == 'hyperliquid').sum())}, binance {int((R.venue == 'binance').sum())})", flush=True)
    R = outcomes(R)
    R = wallet_features(R, W)
    D = R[R.fwd.notna() & R.n_tr.notna()].reset_index(drop=True)
    D["day"] = D.ts // DAY
    print(f"usable rows (>= 20 wallet trades, full 24 h): {len(D):,} over {D.day.nunique()} days; venues {D.venue.value_counts().to_dict()}")
    y = D.fwd.to_numpy(); g = D.day.to_numpy()
    p0 = cv_pred(D[PRICE].to_numpy(float), y, g); p1 = cv_pred(D[PRICE + WALLET].to_numpy(float), y, g)
    r0 = spearmanr(p0, y).correlation; r1 = spearmanr(p1, y).correlation
    rng = np.random.default_rng(0); days = np.unique(g); idx = {d: np.flatnonzero(g == d) for d in days}; diffs = []
    for _ in range(2000):
        s = np.concatenate([idx[d] for d in rng.choice(days, len(days))])
        diffs.append(spearmanr(p1[s], y[s]).correlation - spearmanr(p0[s], y[s]).correlation)
    lo, hi = np.percentile(diffs, [2.5, 97.5])
    print(f"\nOOF Spearman with forward return: price-only {r0:+.3f}   price + wallets {r1:+.3f}   delta {r1 - r0:+.3f} [{lo:+.3f}, {hi:+.3f}]")
    passed = bool(r1 - r0 >= 0.03 and lo > 0)
    print("VERDICT:", "PASS (gate)" if passed else "FAIL")
    print("\nunivariate Spearman with forward return (BH q 0.10 over the wallet features):")
    ps = []
    for k in WALLET:
        m = D[k].notna(); rr = spearmanr(D.loc[m, k], D.loc[m, "fwd"]); ps.append((k, rr.correlation, rr.pvalue, int(m.sum())))
    ps.sort(key=lambda z: z[2]); n = len(ps)
    for i, (k, rho, p, m) in enumerate(ps):
        print(f"  {k:<11} rho {rho:+.3f}  p {p:.3f}  {'*' if p <= 0.10*(i + 1)/n else ' '}  n={m}")
    dm = D.dump_first.notna()
    if dm.sum() > 50:
        print(f"\nsecondary — dump first (-10% before +10%): base rate {D.dump_first[dm].mean()*100:.0f}%;"
              f" mean smart_net when dump {D.smart_net[dm & (D.dump_first == 1)].mean():+.3f} vs not {D.smart_net[dm & (D.dump_first == 0)].mean():+.3f}")
    json.dump({"rows": int(len(D)), "rho_price": r0, "rho_wallets": r1, "delta": r1 - r0, "lo": lo, "hi": hi, "pass": passed,
               "univariate": [{"f": k, "rho": rho, "p": p} for k, rho, p, _ in ps]},
              open(OUT_DIR / "hl_wallets.json", "w"), indent=1, default=float)
    D.to_parquet(OUT_DIR / "hl_wallet_rows.parquet", index=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
