#!/usr/bin/env python3
"""
The +5% call, built so that every flagged row on the page is out of sample.

    python predict5.py

Three periods, each used for one thing only:
  BUILD   Sep 15 2025 - Mar 31 2026   the model is trained here
  CHOOSE  Apr  1 2026 - Jul 16 2026   the threshold is set here, for 70% precision
  PAGE    Jul 17 2026 onward          scored only; nothing is tuned on it

Target: the peak within 24 h of entry (mid of the candle after the spike,
measured from the bar after that) reaches +5%.
Features: only what is known at the spike -- the allow-list below.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import roc_auc_score

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vss.config import OUT_DIR                                 # noqa: E402

FEATS = ["r5", "r1", "qv", "s_hi", "s_lo", "s_cl", "s_rng", "s_body", "s_upw", "s_dnw",
         "s_close_pos", "z_cl", "z_rng", "z_rng_atr", "vol60", "atr60", "m5", "m15", "m60",
         "m240", "pos24", "from_hi7", "qv60_prev", "qv_share", "since_last", "n_today",
         "sofar", "mkt60", "hour", "dow", "best_day_30d", "has_spot", "trade_usd_spike",
         "trades_ratio", "buy_share_spike", "ret_30d", "log_price", "age_days", "am"]
TARGET = 0.05
AIM = 0.70
MIN_PICKS = 15


def ms(s):
    return pd.Timestamp(s, tz="UTC").value // 10**6


def main() -> int:
    P = pd.concat([pd.read_csv(OUT_DIR / "prespike.csv"),
                   pd.read_csv(OUT_DIR / "prespike_tail.csv")], ignore_index=True)
    P = P.drop_duplicates(["symbol", "ts"]).sort_values("ts").reset_index(drop=True)
    P["am"] = P.s_cl.abs()
    P["y"] = (P.max_gain >= TARGET).astype(float)
    A = P.ts < ms("2026-04-01")
    B = (P.ts >= ms("2026-04-01")) & (P.ts < ms("2026-07-17"))
    C = P.ts >= ms("2026-07-17")

    model = HistGradientBoostingClassifier(max_depth=3, max_iter=300, learning_rate=0.04,
                                           min_samples_leaf=40, l2_regularization=1.0,
                                           random_state=0)
    model.fit(P.loc[A, FEATS], P.y[A])
    P["score"] = model.predict_proba(P[FEATS])[:, 1]

    yB, pB = P.y[B].to_numpy(), P.score[B].to_numpy()
    thr = None
    for th in np.sort(np.unique(pB))[::-1]:          # lowest threshold still hitting AIM
        s = pB >= th
        if s.sum() >= MIN_PICKS and yB[s].mean() >= AIM:
            thr = float(th)
    if thr is None:
        sys.exit("aim not reachable on the CHOOSE period")
    P["call"] = P.score >= thr

    def stats(m):
        k, n = int(P.y[m & P.call].sum()), int((m & P.call).sum())
        days = (P.ts[m].max() - P.ts[m].min())/86_400_000
        z = 1.96
        if n:
            p = k/n
            d = 1 + z*z/n
            c = (p + z*z/(2*n))/d
            h = z*np.sqrt(p*(1-p)/n + z*z/(4*n*n))/d
            lo, hi = max(0, c-h), min(1, c+h)
        else:
            p = lo = hi = float("nan")
        first = float(P.y_first[m & P.call].mean()) if n else float("nan")
        down = float((P.min_draw[m & P.call] <= -0.05).mean()) if n else float("nan")
        return {"n": n, "hits": k, "p": p, "lo": lo, "hi": hi,
                "per_month": n/(days/30.4) if days else 0, "first": first, "down": down,
                "base": float(P.y[m].mean()), "spikes": int(m.sum()),
                "auc": float(roc_auc_score(P.y[m], P.score[m]))}

    meta = {"threshold": thr, "aim": AIM, "target": TARGET,
            "build": stats(A), "choose": stats(B), "page": stats(C),
            "build_range": ["2025-09-15", "2026-03-31"],
            "choose_range": ["2026-04-01", "2026-07-16"]}
    P[["symbol", "ts", "score", "call"]].to_csv(OUT_DIR / "pred5.csv", index=False)
    json.dump(meta, open(OUT_DIR / "pred5.json", "w"), default=float)
    for k in ("build", "choose", "page"):
        s = meta[k]
        print(f"{k:<7} spikes {s['spikes']:>5}  base +5% {s['base']:.0%}  AUC {s['auc']:.3f}  "
              f"calls {s['n']:>3} ({s['per_month']:.1f}/mo)  hit {s['p']:.0%} [{s['lo']:.0%}–{s['hi']:.0%}]  "
              f"+5% first {s['first']:.0%}  touched −5% {s['down']:.0%}")
    print(f"threshold {thr:.3f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
