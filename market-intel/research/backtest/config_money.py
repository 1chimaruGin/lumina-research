#!/usr/bin/env python3
"""
Which spike configuration makes the most money once a model picks the trades?

    python config_money.py

Four configurations, all subsets of the 50x spike pool:
    A  5m >= 100x, 1m >= 100x        B  5m >= 50x,  1m >= 50x
    C  5m >= 100x, 1m >= 50x         D  5m >= 50x,  1m >= 100x

For each: a model trained month by month on that configuration's own earlier
spikes, a cut-off chosen only from earlier months' calls, and every call traded
on its real minute path. Test months Apr - Sep 2026.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from vss.config import OUT_DIR                                 # noqa: E402
from predict5 import FEATS                                     # noqa: E402
from recall import MARKET, OOF_FROM, TEST                      # noqa: E402
import exits                                                   # noqa: E402

COST = 0.0012
STAKE = 100.0
CONFIGS = {"A · 5m≥100 & 1m≥100": (100, 100), "B · 5m≥50 & 1m≥50": (50, 50),
           "C · 5m≥100 & 1m≥50": (100, 50), "D · 5m≥50 & 1m≥100": (50, 100)}
EXITS = {"take +5% / stop −5%": dict(tp=0.05, sl=0.05),
         "take +5% / stop −3%": dict(tp=0.05, sl=0.03),
         "take +10% / stop −5%": dict(tp=0.10, sl=0.05),
         "no target / stop −5% / 24h": dict(tp=None, sl=0.05)}


def load():
    P = pd.read_csv(OUT_DIR / "prespike50.csv")
    P["row"] = np.arange(len(P))                       # aligns with feat50_paths.npy
    P = P.drop_duplicates(["symbol", "ts"]).sort_values("ts").reset_index(drop=True)
    P["am"] = P.s_cl.abs()
    P["y"] = (P.max_gain >= 0.05).astype(float)
    P["month"] = pd.to_datetime(P.ts, unit="ms").dt.strftime("%Y-%m")
    cnt = P.groupby("ts").size()
    P["same_min"] = P.ts.map(cnt).astype(float)
    tsv = P.ts.to_numpy()
    P["same_5min"] = (np.searchsorted(tsv, tsv, side="right")
                      - np.searchsorted(tsv, tsv - 5*60_000, side="left")).astype(float)
    return P


def calls_for(P, aim):
    feats = FEATS + MARKET
    P = P.copy()
    P["oof"] = np.nan
    for m in sorted(P.month.unique()):
        if m < OOF_FROM:
            continue
        tr, te = P.month < m, P.month == m
        if tr.sum() < 300 or not te.any():
            continue
        mdl = HistGradientBoostingClassifier(max_depth=3, max_iter=300, learning_rate=0.04,
                                             min_samples_leaf=40, l2_regularization=1.0,
                                             random_state=0).fit(P.loc[tr, feats], P.y[tr])
        P.loc[te, "oof"] = mdl.predict_proba(P.loc[te, feats])[:, 1]
    call = np.zeros(len(P), bool)
    for m in TEST:
        hist = P[(P.month >= OOF_FROM) & (P.month < m) & P.oof.notna()]
        s, y = hist.oof.to_numpy(), hist.y.to_numpy()
        thr = None
        for th in np.sort(np.unique(s))[::-1]:
            k = s >= th
            if k.sum() >= 15 and y[k].mean() >= aim:
                thr = th
        if thr is not None:
            call |= ((P.month == m) & (P.oof >= thr)).to_numpy()
    return P[call]


def money(c, A, ex):
    if c.empty:
        return None
    r = exits.fixed(A[c.row.to_numpy()], sl=ex["sl"], tp=ex["tp"], cost=COST)
    c = c.assign(ret=r)
    pm = c.groupby("month").ret.sum()*STAKE
    eq = np.cumsum(c.sort_values("ts").ret.to_numpy()*STAKE)
    dd = float((eq - np.maximum.accumulate(np.concatenate([[0], eq]))[1:]).min())
    # positions open at once, if each is held until its exit (upper bound: 24h)
    return {"trades": len(c), "win": float((r > 0).mean()), "avg": float(r.mean()),
            "per_month": float(pm.sum()/5.5), "total": float(pm.sum()),
            "worst_month": float(pm.min()), "months_up": int((pm > 0).sum()),
            "months": {k: float(v) for k, v in pm.items()}, "max_dd": dd}


def main() -> int:
    P = load()
    A = np.load(OUT_DIR / "feat50_paths.npy", mmap_mode="r")
    out = []
    test = P.month.isin(TEST)
    for name, (t5, t1) in CONFIGS.items():
        pool = P[(P.r5 >= t5) & (P.r1 >= t1)].reset_index(drop=True)
        tp = pool[pool.month.isin(TEST)]
        base = {ek: money(tp, A, ev) for ek, ev in EXITS.items()}
        print(f"\n=== {name}: {len(pool):,} spikes, {len(tp):,} in test months "
              f"({len(tp)/5.5:.0f}/mo), +5% base {tp.y.mean():.0%}")
        b = base["take +5% / stop −5%"]
        print(f"   trade EVERY spike, +5%/−5%: {b['trades']} trades  win {b['win']:.0%}  "
              f"avg {b['avg']:+.2%}  ${b['per_month']:+,.0f}/mo")
        for aim in (0.65, 0.70):
            c = calls_for(pool, aim)
            row = {"config": name, "aim": aim, "pool": len(pool), "test_spikes": len(tp),
                   "calls": len(c), "calls_mo": len(c)/5.5,
                   "hit": float(c.y.mean()) if len(c) else float("nan"),
                   "minutes": int(c.ts.nunique()), "base": float(tp.y.mean()),
                   "every": {ek: base[ek] for ek in EXITS}, "exits": {}}
            for ek, ev in EXITS.items():
                row["exits"][ek] = money(c, A, ev)
            out.append(row)
            print(f"   model aim {aim:.0%}: {len(c)} calls ({len(c)/5.5:.0f}/mo), "
                  f"reached +5% {row['hit']:.0%}, {row['minutes']} distinct minutes")
            for ek, m in row["exits"].items():
                if m:
                    print(f"      {ek:<28} win {m['win']:.0%}  avg {m['avg']:+.2%}  "
                          f"${m['per_month']:+7,.0f}/mo  worst month ${m['worst_month']:+,.0f}  "
                          f"months up {m['months_up']}/6  worst drawdown ${m['max_dd']:,.0f}")
    (OUT_DIR / "config_money.json").write_text(json.dumps(out, default=float))
    return 0


if __name__ == "__main__":
    sys.exit(main())
