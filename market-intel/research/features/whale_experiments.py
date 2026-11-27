#!/usr/bin/env python3
"""
E1-E6: does trade-level whale / crowd flow explain which spikes run?

    python whale_experiments.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from vss.config import OUT_DIR                                 # noqa: E402
from experiments import bh                                     # noqa: E402

C = 0.0012
SL = 0.05
RNG = np.random.default_rng(11)

LABEL = {
    "m_max_usd": "largest single order in the spike ($)",
    "m_max_share": "largest order's share of the spike minute",
    "m_top3_share": "top-3 orders' share of the spike minute",
    "m_max_vs_med24": "largest order vs token's median trade",
    "m_max_is_buy": "largest order was a buy",
    "m_buy_share": "aggressive-buy share of the spike minute",
    "m_big10k_share": "share from orders ≥ $10K", "m_big10k_n": "number of orders ≥ $10K",
    "m_big10k_buy": "buy share of orders ≥ $10K",
    "m_big50k_share": "share from orders ≥ $50K", "m_big50k_buy": "buy share of orders ≥ $50K",
    "m_bigrel_share": "share from token-relative big orders (≥ own p99)",
    "m_bigrel_n": "number of token-relative big orders",
    "m_bigrel_buy": "buy share of token-relative big orders",
    "m_fills_max": "deepest book sweep (fills in one order)",
    "m_fills_mean": "average sweep depth ($-weighted)",
    "m_gini": "concentration of order sizes (Gini)",
    "m_n": "number of orders in the spike minute", "m_small_n": "number of orders < $1K",
    "m_secs": "seconds of the minute with trading",
    "m_max_at_cum": "how far into the minute's volume the largest order hit",
    "m_max_sec": "second the largest order hit", "m_burst10": "share traded in first 10 s",
    "m_firstbig_sec": "second the first big order hit", "m_firstbig_buy": "first big order was a buy",
    "m_first_trade_buy": "first order of the minute was a buy",
    "m_first5_buy": "buy share of the first 5 orders",
    "m_first_to_max_px": "price run from first order to minute high",
    "m_first_to_min_px": "price drop from first order to minute low",
    "m_rate_vs_24h": "order rate vs token's 24h average",
    "pre1h_buy_share": "aggressive-buy share, 1 h before", "pre6h_buy_share": "aggressive-buy share, 6 h before",
    "pre1h_big_imb": "big-order buy−sell imbalance, 1 h before",
    "pre6h_big_imb": "big-order buy−sell imbalance, 6 h before",
    "pre1h_big_share": "big-order share of volume, 1 h before",
    "pre6h_big_share": "big-order share of volume, 6 h before",
    "pre1h_big_rate": "big-order rate vs normal, 1 h before",
    "pre6h_big_rate": "big-order rate vs normal, 6 h before",
    "pre1h_rate_vs_24h": "order rate vs normal, 1 h before",
    "pre6h_rate_vs_24h": "order rate vs normal, 6 h before",
    "pre10m_buy_share": "aggressive-buy share, 10 min before",
    "pre10m_big_imb": "big-order imbalance, 10 min before",
    "pre10m_rate_vs_24h": "order rate vs normal, 10 min before",
    "post5_small_rate": "small orders/min after vs before (5 min)",
    "post15_small_rate": "small orders/min after vs before (15 min)",
    "post5_trade_rate": "orders/min after vs before (5 min)",
    "post15_trade_rate": "orders/min after vs before (15 min)",
    "post5_buy_share": "aggressive-buy share after (5 min)",
    "post15_buy_share": "aggressive-buy share after (15 min)",
    "post5_small_buy_share": "small-order buy share after (5 min)",
    "post15_small_buy_share": "small-order buy share after (15 min)",
    "post5_big_imb": "big-order imbalance after (5 min)",
    "post15_big_imb": "big-order imbalance after (15 min)",
    "post5_usd_vs_spike": "$ after ÷ spike $ (5 min)",
    "post15_usd_vs_spike": "$ after ÷ spike $ (15 min)",
    "post5_secs_share": "share of seconds with trading after (5 min)",
    "post15_secs_share": "share of seconds with trading after (15 min)",
    "abs_s_cl": "|spike move| (benchmark)", "s_rng": "spike range (benchmark)",
    "r1": "1m reading (current sort)",
}


def load():
    P = pd.read_csv(OUT_DIR / "prespike.csv")
    P["row"] = np.arange(len(P))                       # aligns with feat_paths.npy
    A = np.load(OUT_DIR / "feat_paths.npy", mmap_mode="r")
    Wm = pd.read_csv(OUT_DIR / "whale_minute.csv")
    Cf = pd.read_csv(OUT_DIR / "confirm.csv")[["ts", "symbol", "peak_5", "peak_15",
         "first_5", "first_15", "down_5", "down_15", "big_5", "big_15"]]
    D = P.merge(Wm, on=["symbol", "ts"]).merge(Cf, on=["symbol", "ts"])
    D["abs_s_cl"] = D.s_cl.abs()
    D = D.sort_values("ts").reset_index(drop=True)
    # trade outcomes: -5% stop, else hold to the end of the stored 24h path
    D["ret_0"] = np.where(D.min_draw <= -SL, -SL, D.end_ret) - C
    D["pk_0"] = np.where(D.worst_pre <= -SL, -SL, D.max_gain) - C
    for k in (5, 15):
        rets = np.full(len(D), np.nan)
        for j, row in enumerate(D.row.to_numpy()):
            H, L, Cl = A[row, :, 0], A[row, :, 1], A[row, :, 2]
            e = k - 1                                   # path index of entry bar
            en = (H[e] + L[e])/2
            h, l, c = H[e+1:]/en, L[e+1:]/en, Cl[e+1:]/en
            ok = np.isfinite(c)
            if not ok.any():
                continue
            hit = np.flatnonzero(l[ok] <= 1 - SL)
            rets[j] = (-SL if len(hit) else c[ok][-1] - 1) - C
        D[f"ret_{k}"] = rets
    return D


def score(D, feats, outcome_peak, first, down, big):
    half = D.ts.quantile(0.5)
    H1 = (D.ts <= half).to_numpy()
    vb = pd.qcut(np.log(D.qv), 3, labels=False).to_numpy()
    vt = pd.qcut(D.vol60, 3, labels=False).to_numpy()
    y = D[outcome_peak].to_numpy()
    rows = []
    for f in feats:
        x = D[f].to_numpy(float)
        m = np.isfinite(x) & np.isfinite(y)
        if m.sum() < 300 or np.nanstd(x[m]) == 0:
            continue
        r, p = stats.spearmanr(x[m], y[m])
        rd = stats.spearmanr(x[m], D.min_draw.to_numpy()[m])[0]
        h1 = stats.spearmanr(x[m & H1], y[m & H1])[0]
        h2 = stats.spearmanr(x[m & ~H1], y[m & ~H1])[0]
        wv = [stats.spearmanr(x[m & (vb == b)], y[m & (vb == b)])[0] for b in range(3)]
        wt = [stats.spearmanr(x[m & (vt == b)], y[m & (vt == b)])[0] for b in range(3)]
        q = pd.qcut(pd.Series(x[m]).rank(method="first"), 5, labels=False).to_numpy()
        sub = D.loc[m]
        top, bot = (4, 0) if r > 0 else (0, 4)
        g = lambda c, qq: float(sub[c].to_numpy()[q == qq].mean())
        rows.append({"key": f, "label": LABEL.get(f, f), "n": int(m.sum()), "rho": float(r),
                     "p": float(p), "rho_down": float(rd), "h1": float(h1), "h2": float(h2),
                     "in_vol": bool(all(np.sign(w) == np.sign(r) for w in wv)),
                     "in_volat": bool(all(np.sign(w) == np.sign(r) for w in wt)),
                     "big_top": g(big, top), "big_bot": g(big, bot),
                     "first_top": g(first, top), "first_bot": g(first, bot),
                     "down_top": g(down, top), "down_bot": g(down, bot)})
    keep = bh([r["p"] for r in rows], q=0.05)
    for r, k in zip(rows, keep):
        s = np.sign(r["rho"])
        r["sig"] = bool(k)
        r["robust"] = bool(k and np.sign(r["h1"]) == s and np.sign(r["h2"]) == s
                           and r["in_vol"] and r["in_volat"])
        fg = r["first_top"] - r["first_bot"]
        dg = r["down_top"] - r["down_bot"]
        r["verdict"] = ("none" if not r["robust"] else
                        "better" if fg > 0.03 and dg < 0.05 else
                        "bigger-riskier" if fg > 0.03 else "volatility")
    rows.sort(key=lambda r: -abs(r["rho"]))
    return rows


def within_day(D, feats, peak="max_gain", n_perm=500):
    T = (D.sort_values("ts").groupby(["date", "symbol"]).tail(1)
           .sort_values("r1", ascending=False).groupby("date", group_keys=False).head(10))
    days = [g for _, g in T.groupby("date") if len(g) >= 5]
    res = []
    for f in feats:
        sign = -1 if f in ("m_max_share", "m_top3_share", "m_gini", "m_max_usd",
                           "m_big10k_share", "m_big50k_share", "m_bigrel_share") else 1
        hits, rnd, perm_hits = [], [], np.zeros(n_perm)
        usable = 0
        for g in days:
            x = g[f].to_numpy(float)*sign
            if np.isfinite(x).sum() < len(g)*0.8:
                continue
            usable += 1
            x = np.where(np.isfinite(x), x, -np.inf)
            w = int(np.argmax(g[peak].to_numpy()))
            hits.append(int(np.argmax(x)) == w)
            rnd.append(1/len(g))
            for k in range(n_perm):
                perm_hits[k] += int(np.argmax(RNG.permutation(x))) == w
        if usable < 100:
            continue
        h = float(np.mean(hits))
        perm = perm_hits/usable
        res.append({"key": f, "label": LABEL.get(f, f), "days": usable,
                    "hit": h, "random": float(np.mean(rnd)), "sign": sign,
                    "perm_p": float((perm >= h).mean())})
    res.sort(key=lambda r: -r["hit"])
    return res


def simulate(D, feats, ret, sign_from_h1=True):
    """Causal: threshold = past-60d quantile of the feature; rule chosen by the
    FIRST half's correlation sign only; performance reported for both halves."""
    half = D.ts.quantile(0.5)
    H1 = D.ts <= half
    out = []
    ts = D.ts.to_numpy()
    for f in feats:
        x = D[f].to_numpy(float)
        m1 = H1.to_numpy() & np.isfinite(x) & np.isfinite(D[ret].to_numpy())
        if m1.sum() < 300:
            continue
        s = np.sign(stats.spearmanr(x[m1], D.max_gain.to_numpy()[m1])[0]) or 1
        xs = x*s
        for pct in (0.8, 0.9):
            thr = np.full(len(D), np.nan)
            for i in range(len(D)):
                lo = np.searchsorted(ts, ts[i] - 60*86_400_000)
                w = xs[lo:i]
                w = w[np.isfinite(w)]
                if len(w) >= 150:
                    thr[i] = np.quantile(w, pct)
            take = np.isfinite(xs) & np.isfinite(thr) & (xs >= thr)
            g = D[take & np.isfinite(D[ret].to_numpy())]
            if len(g) < 40:
                continue
            r = g[ret].to_numpy()
            gh1, gh2 = g[g.ts <= half][ret], g[g.ts > half][ret]
            qm = g.groupby(pd.to_datetime(g.ts, unit="ms").dt.to_period("Q").astype(str))[ret].mean()
            out.append({"key": f, "label": LABEL.get(f, f), "pct": pct, "sign": int(s),
                        "trades": len(g), "mean": float(r.mean()), "median": float(np.median(r)),
                        "stopped": float((r <= -SL - C + 1e-9).mean()),
                        "h1": float(gh1.mean()) if len(gh1) else np.nan, "h1n": len(gh1),
                        "h2": float(gh2.mean()) if len(gh2) else np.nan, "h2n": len(gh2),
                        "quarters": {k: float(v) for k, v in qm.items()},
                        "q_pos": int((qm > 0).sum()), "q_n": int(len(qm))})
    out.sort(key=lambda r: -(r["h2"] if r["h2"] == r["h2"] else -9))
    return out


def main() -> int:
    D = load()
    print(f"{len(D):,} spikes with trade data "
          f"({D.date.min()} .. {D.date.max()})", flush=True)
    spike = [k for k in LABEL if k.startswith("m_")] + ["abs_s_cl", "s_rng", "r1"]
    pre = [k for k in LABEL if k.startswith("pre")]
    post5 = [k for k in LABEL if k.startswith("post5")]
    post15 = [k for k in LABEL if k.startswith("post15")]

    E1 = score(D, spike + pre, "max_gain", "y_first", "down_flag", "y_big") if False else None
    D["down_flag"] = (D.min_draw <= -SL).astype(float)
    E1 = score(D, spike + pre, "max_gain", "y_first", "down_flag", "y_big")
    E4 = (score(D, post5, "peak_5", "first_5", "down_5", "big_5")
          + score(D, post15, "peak_15", "first_15", "down_15", "big_15"))

    # E2: who led the spike
    crowd = D.m_top3_share < 0.2
    whale = D.m_top3_share >= 0.5
    trig = D.m_max_at_cum <= 0.1                        # biggest print came first
    buyled = D.m_bigrel_buy >= 0.5
    classes = {
        "crowd-led (top-3 orders < 20%)": crowd,
        "mixed": ~crowd & ~whale,
        "whale-led (top-3 orders ≥ 50%)": whale,
        "whale-led, big orders buying": whale & buyled,
        "whale-led, big orders selling": whale & ~buyled & D.m_bigrel_buy.notna(),
        "largest order FIRST (a trigger)": trig,
        "largest order later (followed the move)": ~trig,
        "crowd-led AND no spot market": crowd & (D.has_spot == 0),
    }
    half = D.ts.quantile(0.5)
    E2 = []
    for lab, m in classes.items():
        g = D[m]
        if len(g) < 40:
            continue
        E2.append({"label": lab, "n": len(g), "share": len(g)/len(D),
                   "med_peak": float(g.max_gain.median()),
                   "big": float(g.y_big.mean()), "first": float(g.y_first.mean()),
                   "down": float((g.min_draw <= -SL).mean()),
                   "ret": float(g.ret_0.mean()), "ret_med": float(g.ret_0.median()),
                   "h1_big": float(g[g.ts <= half].y_big.mean()),
                   "h2_big": float(g[g.ts > half].y_big.mean())})

    top_feats = [r["key"] for r in E1 if r["robust"]][:14] + ["abs_s_cl", "r1"]
    top_feats = list(dict.fromkeys(top_feats))
    E5 = within_day(D, top_feats)

    sim_pre = [r["key"] for r in E1 if r["sig"]][:12]
    E6 = simulate(D, sim_pre, "ret_0")
    E6b = simulate(D, [r["key"] for r in E4 if r["sig"] and r["key"].startswith("post15")][:6], "ret_15")
    E6c = simulate(D, [r["key"] for r in E4 if r["sig"] and r["key"].startswith("post5")][:6], "ret_5")
    base = {k: {"trades": int(D[k].notna().sum()), "mean": float(D[k].mean()),
                "median": float(D[k].median()),
                "h1": float(D[D.ts <= half][k].mean()), "h2": float(D[D.ts > half][k].mean())}
            for k in ("ret_0", "ret_5", "ret_15")}

    payload = {"n": len(D), "from": D.date.min(), "to": D.date.max(),
               "base_big": float(D.y_big.mean()), "base_first": float(D.y_first.mean()),
               "base_down": float((D.min_draw <= -SL).mean()),
               "E1": E1, "E2": E2, "E4": E4, "E5": E5, "E6": E6, "E6_post15": E6b,
               "E6_post5": E6c, "base": base}
    (OUT_DIR / "whale_experiments.json").write_text(json.dumps(payload, default=float))

    print(f"\nbase: +20% {D.y_big.mean():.1%} | +5% first {D.y_first.mean():.1%} | "
          f"-5% {(D.min_draw <= -SL).mean():.1%}")
    print("\nE1+E3  spike-minute and pre-spike flow vs peak (robust = BH + both halves + within volume + within volatility)")
    for r in E1[:30]:
        print(f"  {r['label'][:52]:<53}{r['rho']:+.3f}  H {r['h1']:+.2f}/{r['h2']:+.2f}  "
              f"{'ROBUST' if r['robust'] else ('sig' if r['sig'] else '    ')}  "
              f"+20% {r['big_top']:.1%} vs {r['big_bot']:.1%}  first {r['first_top']:.1%} vs {r['first_bot']:.1%}  "
              f"-5% {r['down_top']:.1%} vs {r['down_bot']:.1%}  [{r['verdict']}]")
    print("\nE2  who led the spike")
    for r in E2:
        print(f"  {r['label']:<44} n {r['n']:>5} ({r['share']:.0%})  med peak {r['med_peak']:+.1%}  "
              f"+20% {r['big']:.1%} (H1 {r['h1_big']:.1%} / H2 {r['h2_big']:.1%})  first {r['first']:.1%}  "
              f"-5% {r['down']:.1%}  trade {r['ret']:+.2%}")
    print("\nE4  after the spike (scored from the DELAYED entry)")
    for r in E4:
        print(f"  {r['label'][:52]:<53}{r['rho']:+.3f}  H {r['h1']:+.2f}/{r['h2']:+.2f}  "
              f"{'ROBUST' if r['robust'] else ('sig' if r['sig'] else '    ')}  "
              f"+20% {r['big_top']:.1%} vs {r['big_bot']:.1%}  first {r['first_top']:.1%} vs {r['first_bot']:.1%}  "
              f"-5% {r['down_top']:.1%} vs {r['down_bot']:.1%}  [{r['verdict']}]")
    print("\nE5  picking the day's winner out of its top 10 (permutation test, 500 shuffles)")
    for r in E5:
        print(f"  {r['label'][:52]:<53}days {r['days']}  hit {r['hit']:.1%}  random {r['random']:.1%}  "
              f"lift {r['hit']/r['random']:.1f}×  perm p {r['perm_p']:.3f}")
    print("\nE6  causal simulations: -5% stop, hold 24h, 12bp; threshold = past-60d quantile; direction fixed on 1st half")
    for k, v in base.items():
        print(f"  baseline {k}: {v['trades']} trades mean {v['mean']:+.2%} median {v['median']:+.2%}  H1 {v['h1']:+.2%} H2 {v['h2']:+.2%}")
    for lab, E in (("spike/pre", E6), ("after 15m", E6b), ("after 5m", E6c)):
        for r in E[:8]:
            print(f"  [{lab}] {r['label'][:44]:<45} p{int(r['pct']*100)} trades {r['trades']:>4}  mean {r['mean']:+.2%} "
                  f"median {r['median']:+.2%}  stopped {r['stopped']:.0%}  H1 {r['h1']:+.2%} (n {r['h1n']})  "
                  f"H2 {r['h2']:+.2%} (n {r['h2n']})  quarters+ {r['q_pos']}/{r['q_n']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
