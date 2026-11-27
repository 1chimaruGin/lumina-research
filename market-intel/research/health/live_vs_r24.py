#!/usr/bin/env python3
"""
Live size model (13 months, prespike50 + live rows) vs the research scorer trained on the
24-month backfill, on the SAME settled live Binance spikes (Sep 11 -> Oct 18 2026), using the
features exactly as the live engine computed them. Both are out of sample on these spikes.
Outcomes per spike from the 1-min store: +10% / +20% in 24 h, bracket +15/-15, TRAIL15 (7 d).
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import json
import sqlite3
import warnings

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.metrics import roc_auc_score

from live.common import DB_PATH
from live.model import PARAMS, BIG_QUANTILE
from predict5 import FEATS
from research.selection.horizon_selector import one_spike, boot_diff
from vss import klines
from vss.config import OUT_DIR

warnings.filterwarnings("ignore")
ALL = FEATS + ["same_min", "same_5min"]


def main() -> int:
    c = sqlite3.connect(DB_PATH)
    L = pd.read_sql("select symbol, ts, features, score_big, max_gain from spikes where venue='binance' and final = 1 "
                    "and features is not null and score_big is not null and ts >= ?", c,
                    params=(int(pd.Timestamp("2026-09-11").timestamp()*1000),))
    F = pd.DataFrame([json.loads(x) for x in L.features])
    L = pd.concat([L.drop(columns=["features"]), F[[x for x in ALL if x in F.columns]]], axis=1)
    L["month"] = pd.to_datetime(L.ts, unit="ms").dt.strftime("%Y-%m")
    missing = [x for x in ALL if x not in L.columns]
    print(f"{len(L)} settled live spikes {L.month.min()}..{L.month.max()}; live feature columns missing: {missing or 'none'}")
    # research model: q90 on log1p(24h peak), backfill months < M
    B = pd.read_parquet(OUT_DIR / "backfill_spikes.parquet")
    B = B[B[ALL].notna().mean(axis=1) > 0.5]
    L["score_r24"] = np.nan
    for M in sorted(L.month.unique()):
        tr = B[B.month < M]
        m = HistGradientBoostingRegressor(loss="quantile", quantile=BIG_QUANTILE, **PARAMS).fit(tr[ALL].astype(float), np.log1p(tr.max_gain.clip(lower=0)))
        te = L.month == M
        L.loc[te, "score_r24"] = m.predict(L.loc[te, ALL].astype(float))
        print(f"  {M}: research model trained on {len(tr):,} backfill spikes ({tr.month.min()}..{tr.month.max()})")
    # outcomes from the 1-min store
    out = []
    for sym, g in L.groupby("symbol"):
        d = klines.load("um", sym)
        if d is None or d.empty:
            continue
        t = d.ts.to_numpy(); h = d.high.to_numpy(float); l = d.low.to_numpy(float); cc = d.close.to_numpy(float)
        v = (d.quote_volume if "quote_volume" in d else d.volume).to_numpy(float)
        for i0, ts in zip(g.index, g.ts):
            i = int(np.searchsorted(t, ts))
            if i < len(t) and t[i] == ts:
                r = one_spike(t, h, l, cc, v, i)
                if r is not None:
                    out.append({"idx": i0, "brk": r[0]["brk"], "trl": r[0]["trl"], "full7": r[0]["full7"]})
    O = pd.DataFrame(out).set_index("idx"); L = L.join(O, how="inner")
    L["day"] = L.ts // 86_400_000
    print(f"{len(L)} with a 24h+ path ({L.full7.mean()*100:.0f}% have the full 7 days; TRAIL15 on the rest is marked to the last bar)")
    res = {}
    y10 = (L.max_gain >= .10).astype(int)
    for k in ("score_big", "score_r24"):
        L[f"p_{k}"] = L.groupby("month")[k].rank(pct=True)
    print(f"\n  {'model':<26}{'AUC +10%':>9}{'top15 n':>9}{'+10%':>7}{'+20%':>7}{'bracket':>9}{'TRAIL15':>9}")
    for k, name in (("score_big", "LIVE (13 m)"), ("score_r24", "RESEARCH (24 m backfill)")):
        top = L[L[f"p_{k}"] >= 0.85]
        res[name] = {"auc10": float(roc_auc_score(y10, L[k])), "n": int(len(top)), "hit10": float((top.max_gain >= .1).mean()),
                     "hit20": float((top.max_gain >= .2).mean()), "bracket": float(top.brk.mean()), "trail": float(top.trl.mean())}
        r = res[name]
        print(f"  {name:<26}{r['auc10']:>9.3f}{r['n']:>9}{r['hit10']*100:>6.0f}%{r['hit20']*100:>6.0f}%{r['bracket']*100:>+8.2f}%{r['trail']*100:>+8.2f}%")
    a = L[L.p_score_big >= .85]; b = L[L.p_score_r24 >= .85]
    for col, nm in (("brk", "bracket"), ("trl", "TRAIL15")):
        bd = boot_diff(a.groupby("day")[col].agg(["sum", "size"]), b.groupby("day")[col].agg(["sum", "size"]))
        res[f"r24_minus_live_{nm}"] = bd
        print(f"  RESEARCH - LIVE, {nm}: {bd[0]*100:+.2f}pp [{bd[1]*100:+.2f},{bd[2]*100:+.2f}]  (day bootstrap)")
    ov = len(set(a.index) & set(b.index))/max(len(a), 1)
    print(f"  top-15% overlap {ov*100:.0f}%   spearman(live, research) {L.score_big.corr(L.score_r24, method='spearman'):.3f}   all-spike +10% rate {y10.mean()*100:.0f}%")
    res["overlap"] = ov
    (OUT_DIR / "live_vs_r24.json").write_text(json.dumps(res, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
