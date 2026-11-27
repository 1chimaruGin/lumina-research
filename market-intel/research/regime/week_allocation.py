#!/usr/bin/env python3
"""
§4.18 (pre-registered): can the good weeks be seen at week start? Walk-forward ridge on
week-start market/BTC/pool predictors -> stake 1/0 or 1/0.5, vs always-trade, OOS.

    python research/regime/week_allocation.py
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import json
import warnings

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
from scipy.stats import spearmanr
from sklearn.linear_model import Ridge

from vss import klines
from vss.config import OUT_DIR

warnings.filterwarnings("ignore")
DAY, WEEK = 86_400_000, 7*86_400_000
PRED = ["mkt7", "mkt28", "mkt_d", "btc7", "btc28", "btcvol14", "spk_ratio", "pool_ev", "pool_big20"]
TRAIN_MIN = 26


def bh(p, q=0.10):
    p = np.asarray(p); o = np.argsort(p); m = len(p); keep = np.zeros(m, bool); k = 0
    for r, i in enumerate(o, 1):
        if p[i] <= q*r/m:
            k = r
    keep[o[:k]] = True
    return keep


def main() -> int:
    E = pd.read_parquet(OUT_DIR / "horizon_selector_rows.parquet")
    P = E[E.p_A >= 0.85].copy()
    allsp = pd.read_parquet(OUT_DIR / "backfill_spikes.parquet")[["ts"]]
    M = pd.read_parquet(OUT_DIR / "market_daily_up10.parquet").sort_values("day").set_index("day")
    btc = pq.read_table(klines.store_path("um", "BTCUSDT"), columns=["ts", "close"]).to_pandas()
    btc = btc.groupby(btc.ts // DAY).close.last()
    w0 = (pd.Timestamp("2024-12-02", tz="UTC").value // 10**6)
    weeks = np.arange(w0, int(P.ts.max()) + 1, WEEK)
    rows = []
    for ws in weeks:
        d = ws // DAY
        g = P[(P.ts >= ws) & (P.ts < ws + WEEK)]
        if len(g) < 5:
            continue
        mk = M.loc[d-28:d-1, "up10"]; bt = btc.loc[d-29:d-1]
        prior = P[(P.ts >= ws - 35*DAY) & (P.ts < ws - 7*DAY)]
        rows.append({"week": pd.Timestamp(ws, unit="ms").date(), "n": len(g), "pnl": g.agent.sum(), "ev": g.agent.mean(),
                     "mkt7": mk.tail(7).mean(), "mkt28": mk.mean(), "mkt_d": mk.tail(7).mean() - mk.mean(),
                     "btc7": bt.iloc[-1]/bt.iloc[-8] - 1 if len(bt) >= 8 else np.nan, "btc28": bt.iloc[-1]/bt.iloc[0] - 1 if len(bt) >= 28 else np.nan,
                     "btcvol14": bt.pct_change().tail(14).std(),
                     "spk_ratio": ((allsp.ts >= ws - 7*DAY) & (allsp.ts < ws)).sum() / max(((allsp.ts >= ws - 28*DAY) & (allsp.ts < ws)).sum()/4, 1),
                     "pool_ev": prior.agent.mean() if len(prior) >= 10 else np.nan, "pool_big20": prior.big20_7d.mean() if len(prior) >= 10 else np.nan})
    W = pd.DataFrame(rows).dropna().reset_index(drop=True)
    print(f"{len(W)} weeks {W.week.min()}..{W.week.max()}, pool spikes/week median {W.n.median():.0f}, weeks with pnl<0: {(W.pnl < 0).mean()*100:.0f}%")
    # (1) univariate
    ps, out = [], []
    for c in PRED:
        r, p = spearmanr(W[c], W.ev); ps.append(p); out.append((c, r, p))
    keep = bh(ps)
    print("\n(1) Spearman with the week's agent EV (BH q 0.10):")
    for (c, r, p), k in zip(out, keep):
        print(f"  {c:<11} rho {r:+.3f}  p {p:.3f}  {'*' if k else ''}")
    # (2) walk-forward ridge allocation
    W["pred"] = np.nan
    for i in range(TRAIN_MIN, len(W)):
        tr = W.iloc[:i]; mu, sd = tr[PRED].mean(), tr[PRED].std().replace(0, 1)
        m = Ridge(alpha=5.0).fit((tr[PRED] - mu)/sd, tr.ev)
        W.loc[i, "pred"] = m.predict(((W.loc[[i], PRED] - mu)/sd))[0]
    O = W[W.pred.notna()].copy()
    O["onoff"] = np.where(O.pred > 0, 1.0, 0.0); O["half"] = np.where(O.pred > 0, 1.0, 0.5)
    res = {"weeks_oos": int(len(O)), "univariate": [{"pred": c, "rho": float(r), "p": float(p), "bh": bool(k)} for (c, r, p), k in zip(out, keep)]}
    rng = np.random.default_rng(0)
    def dd8(x):
        c = np.cumsum(x); return float(np.max(np.maximum.accumulate(c) - c))
    base = O.pnl.to_numpy()
    print(f"\n(2) out-of-sample weeks: {len(O)} ({O.week.min()}..{O.week.max()}); weeks the model says 'on': {O.onoff.mean()*100:.0f}%")
    print(f"  {'rule':<14}{'total PnL (units)':>18}{'per-week mean':>15}{'Sharpe/wk':>11}{'max DD':>9}{'vs always (block boot)':>32}")
    for name, stake in (("always", np.ones(len(O))), ("ON/OFF", O.onoff.to_numpy()), ("HALF", O.half.to_numpy())):
        x = base*stake; diff = x - base
        bs = []
        for _ in range(4000):
            st = rng.integers(0, len(O) - 4, len(O)//4)                 # 4-week blocks
            k = np.concatenate([np.arange(s, s+4) for s in st])
            bs.append(diff[k].sum())
        lo, hi = np.percentile(bs, [2.5, 97.5])
        res[name] = {"total": float(x.sum()), "mean": float(x.mean()), "sharpe": float(x.mean()/x.std()) if x.std() else 0.0, "maxdd": dd8(x),
                     "diff": float(diff.sum()), "diff_ci": [float(lo), float(hi)]}
        r = res[name]
        print(f"  {name:<14}{r['total']:>18.2f}{r['mean']:>15.3f}{r['sharpe']:>11.3f}{r['maxdd']:>9.2f}" + ("" if name == "always" else f"{r['diff']:>+12.2f} [{lo:+.2f},{hi:+.2f}]"))
    on = O[O.onoff == 1]; off = O[O.onoff == 0]
    print(f"  weeks predicted ON: {len(on)} mean EV/trade {on.ev.mean()*100:+.2f}%   OFF: {len(off)} mean EV/trade {off.ev.mean()*100:+.2f}%")
    v = res["ON/OFF"]; h = res["HALF"]
    res["verdict"] = {k: ("KEEP" if res[k]["diff"] > 0 and res[k]["diff_ci"][0] > 0 else "DROP") for k in ("ON/OFF", "HALF")}
    print("\nVERDICT", res["verdict"])
    (OUT_DIR / "week_allocation.json").write_text(json.dumps(res, indent=1, default=float))
    W.to_parquet(OUT_DIR / "week_allocation_rows.parquet")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
