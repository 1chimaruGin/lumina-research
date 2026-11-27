#!/usr/bin/env python3
"""
Do the spike-cause factors earn a place in the score?

    python cause_features.py

spike_cause.py established WHAT accompanies a spike. That is a different
question from whether it helps RANK one. Three groups, and only the last two
are open:

  already in        mkt60, n_today, sofar, since_last, same_min, same_5min,
                    has_spot -- crowding and spot EXISTENCE are covered.
  available, never  btc_ret_1h, btc_ret_24h, spot_share_24h. They sit in the
  used              csv and no model has ever taken them.
  new               spot_r_at (spot volume ratio in the perp spike minute),
                    spot_pre (how many minutes earlier spot spiked, causal),
                    spot_qv_at (spot dollars in that minute).

Judged on top-slice precision and AUC, NOT on permutation importance. That
lesson was expensive: importance ranked buy_share_spike first of 41 and
ablation showed removing it costs nothing, because importance scores r2 on the
quantile prediction rather than the top of the ranking, which is all we trade.

The spot columns are present for 65% of rows. HistGB routes NaN natively, so
they are offered on the full set, and the spot-covered subset is reported
separately so they get a fair hearing on rows where they actually exist.
"""

from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import json
import warnings

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.metrics import roc_auc_score

from improve_models import wilson
from rank_harness import FIRST_TEST, GB
from vss.config import OUT_DIR

warnings.filterwarnings("ignore")
UNUSED = ["btc_ret_1h", "btc_ret_24h", "spot_share_24h"]
NEW = ["spot_r_at", "spot_pre", "spot_qv_at"]


def load():
    import joblib
    base = joblib.load("live/models/big_2026-10.joblib")["features"]
    P = pd.read_csv(OUT_DIR / "prespike50.csv")
    S = pd.read_parquet(OUT_DIR / "spike_cause.parquet")
    keep = ["symbol", "ts"] + [c for c in NEW if c in S.columns]
    P = P.merge(S[keep], on=["symbol", "ts"], how="left")
    P["am"] = P.s_cl.abs()
    P["peak"] = P.max_gain.clip(lower=0.0)
    P["month"] = pd.to_datetime(P.ts, unit="ms").dt.strftime("%Y-%m")
    P["d"] = pd.to_datetime(P.ts, unit="ms").dt.strftime("%Y-%m-%d")
    tsv = P.sort_values("ts").ts.to_numpy()
    P = P.sort_values("ts").reset_index(drop=True)
    P["same_min"] = P.ts.map(P.groupby("ts").size()).astype(float)
    P["same_5min"] = (np.searchsorted(tsv, tsv, side="right")
                      - np.searchsorted(tsv, tsv - 300_000, side="left")).astype(float)
    # spot_pre is None when spot never spiked; that is information, not absence
    if "spot_pre" in P.columns:
        P["spot_pre"] = P.spot_pre.astype(float)
    return P, [c for c in base if c in P.columns]


def walk(P, feats):
    s = pd.Series(np.nan, index=P.index, dtype=float)
    for m in sorted(x for x in P.month.unique() if x >= FIRST_TEST):
        tr, te = P.month < m, P.month == m
        if tr.sum() < 400 or not te.any():
            continue
        use = [f for f in feats if P.loc[tr, f].nunique(dropna=True) > 1]
        s[te] = HistGradientBoostingRegressor(loss="quantile", quantile=0.90, **GB).fit(
            P.loc[tr, use], np.log1p(P.loc[tr, "peak"])).predict(P.loc[te, use])
    return s


def judge(P, s, mask=None):
    D = P.loc[s.notna()].copy(); D["s"] = s[s.notna()]
    if mask is not None:
        D = D[mask.reindex(D.index).fillna(False)]
    if len(D) < 200:
        return None
    o = {"n": len(D), "auc": roc_auc_score((D.peak >= .10).astype(int), D.s)}
    for q, nm in ((0.01, "top1"), (0.05, "top5")):
        k = max(int(round(len(D)*q)), 1)
        t = D.nlargest(k, "s")
        o[nm] = float((t.peak >= 0.20).mean()); o[nm+"_n"] = len(t)
        o[nm+"_k"] = int((t.peak >= 0.20).sum())
    return o


def boot(P, sa, sb, q=0.01, n=800, seed=0):
    """Day bootstrap on the gap in top-slice precision between two scorings."""
    D = P.loc[sa.notna() & sb.notna()].copy()
    D["a"], D["b"] = sa[D.index], sb[D.index]
    rng = np.random.default_rng(seed); days = D.d.unique(); g = []
    for _ in range(n):
        S = pd.concat([D[D.d == x] for x in rng.choice(days, len(days), replace=True)])
        k = max(int(round(len(S)*q)), 1)
        g.append(float((S.nlargest(k, "a").peak >= .20).mean())
                 - float((S.nlargest(k, "b").peak >= .20).mean()))
    return float(np.percentile(g, 2.5)), float(np.percentile(g, 97.5)), float(np.mean(np.array(g) > 0))


def main() -> int:
    P, base = load()
    cov = P.spot_r_at.notna() if "spot_r_at" in P.columns else None
    print(f"\n{len(P)} spikes | base model {len(base)} features | "
          f"spot columns present on {cov.mean():.0%} of rows\n")

    arms = {"base (shipped 41)": base,
            "+ btc state": base + ["btc_ret_1h", "btc_ret_24h"],
            "+ spot_share_24h": base + ["spot_share_24h"],
            "+ spot minute (3 new)": base + [c for c in NEW if c in P.columns],
            "+ everything untested": base + UNUSED + [c for c in NEW if c in P.columns]}
    S, res = {}, {}
    for name, f in arms.items():
        f = [x for x in dict.fromkeys(f) if x in P.columns]
        S[name] = walk(P, f)
        res[name] = judge(P, S[name])
    print("=== all rows ===")
    print(f"  {'arm':<24}{'AUC+10%':>9}{'top1% >=20%':>13}{'wilson':>13}{'top5% >=20%':>13}")
    for name, r in res.items():
        lo, hi = wilson(r["top1_k"], r["top1_n"])
        print(f"  {name:<24}{r['auc']:>9.4f}{r['top1']:>12.1%}"
              f"   [{lo:.0%},{hi:.0%}]".ljust(13) + f"{r['top5']:>12.1%}")
    print()
    print("=== spot-covered rows only (where the new columns exist) ===")
    print(f"  {'arm':<24}{'n':>6}{'AUC+10%':>9}{'top1% >=20%':>13}{'top5% >=20%':>13}")
    for name in arms:
        r = judge(P, S[name], cov)
        if r:
            print(f"  {name:<24}{r['n']:>6}{r['auc']:>9.4f}{r['top1']:>12.1%}{r['top5']:>12.1%}")
    print()
    print("=== is any gain real? day bootstrap vs base, top 1% ===")
    for name in list(arms)[1:]:
        lo, hi, p = boot(P, S[name], S["base (shipped 41)"])
        d = res[name]["top1"] - res["base (shipped 41)"]["top1"]
        print(f"  {name:<24} gap {d:+.1%}  95% CI [{lo:+.1%},{hi:+.1%}]  P(better)={p:.0%}")
    (OUT_DIR/"cause_features.json").write_text(json.dumps(res, indent=1, default=float))
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
