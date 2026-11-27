#!/usr/bin/env python3
"""Score every pre-spike factor against peak after; write prespike_score.json."""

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

GROUPS = {
    "Spike minute": {
        "s_cl": "close vs open", "s_hi": "high vs open", "s_rng": "range",
        "s_close_pos": "close position in range", "s_upw": "upper wick",
        "s_dnw": "lower wick", "z_rng": "range ÷ token's normal volatility",
        "z_cl": "close move ÷ token's normal volatility",
        "buy_share_spike": "taker-buy share of the spike minute",
        "trade_usd_spike": "average trade size in the spike ($)",
        "trade_usd_ratio": "trade size vs prior hour",
        "trades_ratio": "trade count vs prior hour", "r1": "1m reading",
        "abs_s_cl": "|close vs open| (either direction)",
        "r5": "5m reading", "qv": "spike volume ($)",
    },
    "Before the spike: price": {
        "m5": "return, prior 5 min", "m15": "return, prior 15 min",
        "m60": "return, prior 1 h", "m240": "return, prior 4 h",
        "ret_24h": "return, prior 24 h", "ret_7d": "return, prior 7 d",
        "ret_30d": "return, prior 30 d", "pos24": "position in 24h range",
        "abs_m60": "|return, prior 1 h|", "abs_m240": "|return, prior 4 h|",
        "abs_ret_24h": "|return, prior 24 h|", "abs_ret_7d": "|return, prior 7 d|",
        "from_hi7": "distance below 7-day high", "from_hi30": "distance below 30-day high",
        "best_day_30d": "biggest daily pump in prior 30 d",
        "vol60": "1h realised volatility", "atr60": "1h ATR ÷ price",
        "range24_vs_7d": "24h range vs 7-day average (squeeze)",
        "log_price": "price level (log)",
    },
    "Before the spike: volume & flow": {
        "qv60_prev": "$ volume, prior hour", "qv_share": "spike ÷ prior-hour volume",
        "vol24_vs_7d": "24h volume vs 7-day average",
        "buy_share_60m": "taker-buy share, prior hour",
        "buy_share_24h": "taker-buy share, prior 24 h",
    },
    "Positioning (open interest, funding)": {
        "oi_usd": "open interest ($)", "oi_chg_1h": "OI change, prior 1 h",
        "oi_chg_24h": "OI change, prior 24 h", "oi_to_vol24": "OI ÷ 24h volume",
        "top_pos_ratio": "top traders long/short (positions)",
        "global_acct_ratio": "all accounts long/short",
        "taker_ratio_5m": "taker buy/sell ratio, last 5 min",
        "funding": "funding rate in force", "abs_funding": "|funding rate|",
    },
    "Token & market": {
        "has_spot": "has a Binance spot market", "spot_share_24h": "spot share of 24h volume",
        "n_venues": "number of venues listing it (today's snapshot)",
        "age_days": "days of history on Binance perps", "since_last": "minutes since token's last spike",
        "n_today": "token's spikes so far today", "sofar": "market-wide spikes so far today",
        "mkt60": "market-wide spikes, prior hour", "btc_ret_1h": "BTC return, prior 1 h",
        "btc_ret_24h": "BTC return, prior 24 h", "abs_btc_ret_24h": "|BTC return, prior 24 h|",
        "hour": "hour of day (UTC)",
    },
}


def rho(x, y):
    m = np.isfinite(x) & np.isfinite(y)
    if m.sum() < 60 or np.nanstd(x[m]) == 0:
        return np.nan, np.nan, int(m.sum())
    r, p = stats.spearmanr(x[m], y[m])
    return float(r), float(p), int(m.sum())


def main() -> int:
    F = pd.read_csv(OUT_DIR / "prespike.csv").sort_values("ts").reset_index(drop=True)
    # Size of a move regardless of direction. Rank correlation cannot see a U:
    # spike direction scores ~0 while both of its tails pay.
    for c in ("s_cl", "m60", "m240", "ret_24h", "ret_7d", "btc_ret_24h", "funding"):
        F["abs_" + c] = F[c].abs()
    half = F.ts.quantile(0.5)
    H1, H2 = (F.ts <= half).to_numpy(), (F.ts > half).to_numpy()
    vb = pd.qcut(np.log(F.qv), 3, labels=False).to_numpy()
    peak, down = F.max_gain.to_numpy(), F.min_draw.to_numpy()
    first, big = F.y_first.to_numpy(float), F.y_big.to_numpy(float)
    base_big, base_first = big.mean(), first.mean()

    rows = []
    for grp, feats in GROUPS.items():
        for k, lab in feats.items():
            x = F[k].to_numpy(float)
            rp, pp, n = rho(x, peak)
            if not np.isfinite(rp):
                continue
            rd, _, _ = rho(x, down)
            rf, _, _ = rho(x, first)
            r1, _, _ = rho(np.where(H1, x, np.nan), peak)
            r2, _, _ = rho(np.where(H2, x, np.nan), peak)
            within = [rho(np.where(vb == b_, x, np.nan), peak)[0] for b_ in range(3)]
            # quintiles (ties -> rank first)
            m = np.isfinite(x)
            q = np.full(len(x), -1)
            q[m] = pd.qcut(pd.Series(x[m]).rank(method="first"), 5, labels=False)
            qd = []
            for j in range(5):
                s = q == j
                qd.append({"n": int(s.sum()), "med": float(np.median(peak[s])),
                           "big": float(big[s].mean()), "first": float(first[s].mean()),
                           "down": float((down[s] <= -0.05).mean()),
                           "lo": float(np.nanmin(x[s])), "hi": float(np.nanmax(x[s]))})
            rows.append({"key": k, "label": lab, "group": grp, "n": n,
                         "rho": rp, "p": pp, "rho_down": rd, "rho_first": rf,
                         "h1": r1, "h2": r2, "within": within, "q": qd,
                         "is_new": k in ("buy_share_spike", "buy_share_60m",
                             "buy_share_24h", "trade_usd_spike", "trade_usd_ratio",
                             "trades_ratio", "vol24_vs_7d", "ret_24h", "ret_7d",
                             "ret_30d", "best_day_30d", "range24_vs_7d", "from_hi30",
                             "age_days", "log_price", "oi_usd", "oi_chg_1h",
                             "oi_chg_24h", "oi_to_vol24", "top_pos_ratio",
                             "global_acct_ratio", "taker_ratio_5m", "funding",
                             "has_spot", "spot_share_24h", "btc_ret_1h",
                             "btc_ret_24h", "n_venues", "abs_m60", "abs_m240",
                             "abs_ret_24h", "abs_ret_7d", "abs_funding",
                             "abs_btc_ret_24h")})
    keep = bh([r["p"] for r in rows], q=0.05)
    for r, k in zip(rows, keep):
        sgn = np.sign(r["rho"])
        r["sig"] = bool(k)
        r["halves"] = bool(np.sign(r["h1"]) == sgn and np.sign(r["h2"]) == sgn)
        r["in_vol"] = bool(all(np.isfinite(w) and np.sign(w) == sgn for w in r["within"]))
        # direction of the extra move: does it improve "+5% before -5%", or only
        # widen both tails?
        top, bot = (r["q"][4], r["q"][0]) if sgn > 0 else (r["q"][0], r["q"][4])
        r["big_lift"] = top["big"]/max(bot["big"], 1e-9)
        r["first_gap"] = top["first"] - bot["first"]
        r["down_gap"] = top["down"] - bot["down"]
        if not (r["sig"] and r["halves"] and r["in_vol"]):
            r["verdict"] = "none"
        elif r["first_gap"] > 0.03 and r["down_gap"] < 0.05:
            r["verdict"] = "better"
        elif r["first_gap"] > 0.03:
            r["verdict"] = "bigger-riskier"
        else:
            r["verdict"] = "volatility"
    rows.sort(key=lambda r: -abs(r["rho"]))
    out = {"n": len(F), "from": F.date.min(), "to": F.date.max(),
           "base_big": float(base_big), "base_first": float(base_first),
           "base_down": float((down <= -0.05).mean()),
           "med_peak": float(np.median(peak)), "rows": rows,
           "groups": list(GROUPS)}
    (OUT_DIR / "prespike_score.json").write_text(json.dumps(out, default=float))
    print(f"{len(F):,} spikes | base P(>=+20%) {base_big:.1%} | P(+5% first) {base_first:.1%}\n")
    print(f"{'factor':<44}{'n':>5}{'rho':>7}{'down':>7}{'H1':>6}{'H2':>6}  in-vol  "
          f"{'big lift':>8}{'first Δ':>8}{'down Δ':>8}  verdict")
    for r in rows:
        print(f"{r['label'][:43]:<44}{r['n']:>5}{r['rho']:>+7.3f}{r['rho_down']:>+7.3f}"
              f"{r['h1']:>+6.2f}{r['h2']:>+6.2f}  {'yes' if r['in_vol'] else ' no'}   "
              f"{r['big_lift']:>7.1f}×{r['first_gap']*100:>+7.1f}{r['down_gap']*100:>+8.1f}  "
              f"{r['verdict'] if r['sig'] else '(n.s.)'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
