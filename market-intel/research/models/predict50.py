#!/usr/bin/env python3
"""
+5% calls for the 50x page, walked forward month by month.

    python predict50.py

Same protocol recall.py measured: every month from Dec 2025 is scored by a model
trained only on earlier months; each month's cut-off is the lowest score whose
EARLIER out-of-fold calls hit 70% on at least 15 calls. Features are the base
set plus how many qualifying spikes fired in the same minute / 5 minutes.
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
from recall import MARKET, OOF_FROM, load                      # noqa: E402

AIM = 0.70


def wilson(k, n, z=1.96):
    if not n:
        return float("nan"), float("nan")
    p = k/n
    d = 1 + z*z/n
    c = (p + z*z/(2*n))/d
    h = z*np.sqrt(p*(1-p)/n + z*z/(4*n*n))/d
    return max(0.0, c-h), min(1.0, c+h)


def main() -> int:
    P = load("50x")
    feats = FEATS + MARKET
    P["score"] = np.nan
    months = sorted(P.month.unique())
    for m in months:
        if m < OOF_FROM:
            continue
        tr, te = P.month < m, P.month == m
        mdl = HistGradientBoostingClassifier(max_depth=3, max_iter=300, learning_rate=0.04,
                                             min_samples_leaf=40, l2_regularization=1.0,
                                             random_state=0).fit(P.loc[tr, feats], P.y[tr])
        P.loc[te, "score"] = mdl.predict_proba(P.loc[te, feats])[:, 1]
    P["call"] = False
    cuts = {}
    for m in months:
        if m <= OOF_FROM:
            continue
        hist = P[(P.month >= OOF_FROM) & (P.month < m) & P.score.notna()]
        s, y = hist.score.to_numpy(), hist.y.to_numpy()
        thr = None
        for th in np.sort(np.unique(s))[::-1]:
            k = s >= th
            if k.sum() >= 15 and y[k].mean() >= AIM:
                thr = float(th)
        cuts[m] = thr
        if thr is not None:
            P.loc[(P.month == m) & (P.score >= thr), "call"] = True

    def block(mask):
        c = P[mask & P.call]
        lo, hi = wilson(int(c.y.sum()), len(c))
        days = (P.ts[mask].max() - P.ts[mask].min())/86_400_000
        mins = c.groupby("ts").y.mean()
        g = c.groupby("ts").size()
        return {"n": len(c), "hits": int(c.y.sum()),
                "p": float(c.y.mean()) if len(c) else float("nan"), "lo": lo, "hi": hi,
                "per_month": len(c)/(days/30.4) if days else 0,
                "minutes": int(c.ts.nunique()),
                "p_by_minute": float(mins.mean()) if len(mins) else float("nan"),
                "biggest_minute": int(g.max()) if len(g) else 0,
                "first": float(c.y_first.mean()) if len(c) else float("nan"),
                "down": float((c.min_draw <= -0.05).mean()) if len(c) else float("nan"),
                "base": float(P.y[mask].mean()), "spikes": int(mask.sum())}

    ms = lambda s: pd.Timestamp(s, tz="UTC").value // 10**6
    page = P.ts >= ms("2026-07-17")
    earlier = (P.ts >= ms("2026-01-01")) & (P.ts < ms("2026-07-17"))
    per_month = {m: {"n": int(((P.month == m) & P.call).sum()),
                     "p": float(P.y[(P.month == m) & P.call].mean())
                     if ((P.month == m) & P.call).any() else None,
                     "cut": cuts.get(m)} for m in months if m > OOF_FROM}
    meta = {"mode": "walk", "aim": AIM, "target": 0.05, "oof_from": OOF_FROM,
            "page": block(page), "earlier": block(earlier), "months": per_month}
    P[["symbol", "ts", "score", "call"]].to_csv(OUT_DIR / "pred50.csv", index=False)
    json.dump(meta, open(OUT_DIR / "pred50.json", "w"), default=float)
    for k in ("earlier", "page"):
        b = meta[k]
        print(f"{k:<8} calls {b['n']:>4} ({b['per_month']:.0f}/mo)  hit {b['p']:.0%} [{b['lo']:.0%}–{b['hi']:.0%}] "
              f"| minutes {b['minutes']} hit/min {b['p_by_minute']:.0%} biggest {b['biggest_minute']} "
              f"| +5% first {b['first']:.0%}  −5% {b['down']:.0%} | base {b['base']:.0%}")
    print({m: f"{v['n']}@{(v['p'] or 0):.0%} cut {v['cut'] if v['cut'] is None else round(v['cut'],3)}"
           for m, v in per_month.items()})
    return 0


if __name__ == "__main__":
    sys.exit(main())
