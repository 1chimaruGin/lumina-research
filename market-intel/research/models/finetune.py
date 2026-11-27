#!/usr/bin/env python3
"""
The four phases, evaluated end to end and written out for the page.

    python finetune.py

Phase 1 is features.py and exits.py; this consumes them.
Phase 2 is the hand rule on the spike bar's shape.
Phase 3 is model.py, walked forward by quarter.
Phase 4 asks the only question that pays: what does any of it earn.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from vss.config import OUT_DIR                                 # noqa: E402
import exits                                                   # noqa: E402

C = 0.0012
GRID = [0.015, 0.02, 0.025, 0.03, 0.04, 0.05, 0.08]


def main() -> int:
    F = pd.read_csv(OUT_DIR / "feat.csv")
    A = np.load(OUT_DIR / "feat_paths.npy")
    S = pd.read_csv(OUT_DIR / "scores.csv")
    M = json.loads((OUT_DIR / "model.json").read_text())
    F = F.merge(S[["ts", "symbol", "score"]], on=["ts", "symbol"], how="left")

    # the traded universe: the published configuration, unchanged
    last = F.sort_values("ts").groupby(["date", "symbol"]).tail(1)
    T = (last.sort_values("r1", ascending=False)
             .groupby("date", group_keys=False).head(5)
             .sort_values("ts").reset_index())
    At = A[T["index"].to_numpy()]
    T["hand"] = (T.s_cl.abs() >= 0.05) | (T.s_rng >= 0.15)
    T["big"] = (T.max_gain >= 0.20).astype(int)
    qs = sorted(T.quarter.unique())
    Q = T.quarter.to_numpy()

    def sel(nm):
        top = T.score >= T.score.quantile(0.80)
        return {"all": np.ones(len(T), bool), "hand": T.hand.values,
                "model": top.values, "both": (T.hand & top).values,
                "either": (T.hand | top).values}[nm]

    # ---- phase 2: the U ----------------------------------------------------
    B = [(-9, -.05, "≤ −5%"), (-.05, -.02, "−5 to −2%"), (-.02, 0, "−2 to 0%"),
         (0, .02, "0 to +2%"), (.02, .05, "+2 to +5%"), (.05, 9, "≥ +5%")]
    pk5 = exits.peak(At, 0.05, C)
    direc = []
    for lo, hi, lab in B:
        m = ((T.s_cl >= lo) & (T.s_cl < hi)).values
        direc.append({"label": lab, "n": int(m.sum()),
                      "mean": float(pk5[m].mean()),
                      "big": float(T.big[m].mean()),
                      "stop": float((T.worst_pre[m] <= -0.05).mean())})
    strong = T.hand.values
    quarters = [{"q": q,
                 "s_n": int(((Q == q) & strong).sum()),
                 "s_mean": float(pk5[(Q == q) & strong].mean()),
                 "s_big": float(T.big[(Q == q) & strong].mean()),
                 "r_mean": float(pk5[(Q == q) & ~strong].mean()),
                 "r_big": float(T.big[(Q == q) & ~strong].mean())}
                for q in qs if ((Q == q) & strong).sum() >= 10]

    stops = [{"sl": s,
              "hand": float(exits.fixed(At[strong], s, None, C).sum()*100),
              "all": float(exits.fixed(At, s, None, C).sum()*100),
              "per": [float(exits.fixed(At[strong & (Q == q)], s, None, C).sum()*100)
                      for q in qs]}
             for s in GRID]
    fires = float((np.abs(exits.fixed(At[strong], 0.03, None, 0.0) + 0.03)
                   < 1e-9).mean())

    # ---- phase 4: walk forward ---------------------------------------------
    wf = []
    for nm in ("all", "hand", "model", "both", "either"):
        s_, per, tot, n = sel(nm), [], 0.0, 0
        for i, q in enumerate(qs):
            if i < 2:
                continue
            tr, te = s_ & (Q != q) & np.isin(Q, qs[:i]), s_ & (Q == q)
            if tr.sum() < 40 or te.sum() < 5:
                per.append(None)
                continue
            b = max(GRID, key=lambda x: exits.fixed(At[tr], x, None, C).sum())
            r = exits.fixed(At[te], b, None, C)
            per.append(float(r.sum()*100))
            tot += float(r.sum()*100)
            n += int(te.sum())
        m = s_ & np.isin(Q, qs[2:])
        f3 = exits.fixed(At[m], 0.03, None, C)
        wf.append({"name": nm, "per": per, "tot": tot, "n": n,
                   "fix_tot": float(f3.sum()*100), "fix_n": int(m.sum()),
                   "fix_per": [float(exits.fixed(At[m & (Q == q)], 0.03, None, C).sum()*100)
                               for q in qs[2:]],
                   "fix_mean": float(f3.mean()),
                   "peak": float(exits.peak(At[m], 0.03, C).mean())})

    # ---- phase 4b: the whole exit family, with hindsight -------------------
    Ah, Qh = At[strong], Q[strong]
    cand = []
    for sl in (0.02, 0.03, 0.05, 0.08):
        for arm in (0.0, 0.05, 0.10, 0.20):
            for w in (0.05, 0.10, 0.20, 0.35, 0.50):
                cand.append((f"trail · stop −{sl:.0%} · arm +{arm:.0%} · width {w:.0%}",
                             exits.trail(Ah, sl, arm, w, C)))
        for tp in (0.05, 0.10, 0.15, 0.20, 0.30, 0.50):
            cand.append((f"take +{tp:.0%} · stop −{sl:.0%}",
                         exits.fixed(Ah, sl, tp, C)))
        for mm in (15, 60, 180, 480, 1440):
            cand.append((f"hold {mm} min · stop −{sl:.0%}",
                         exits.timed(Ah, mm, sl, C)))
    cand.sort(key=lambda x: -x[1].mean())
    fam = [{"label": nm, "mean": float(r.mean()), "tot": float(r.sum()*100),
            "win": float((r > 0).mean()),
            "per": [float(r[Qh == q].sum()*100) for q in qs]}
           for nm, r in cand[:8]]
    allpos = sum(1 for _, r in cand if all(r[Qh == q].sum() > 0 for q in qs))
    ceil = exits.peak(Ah, 0.03, C)

    payload = {
        "generated": pd.Timestamp.now(tz="UTC").isoformat(),
        "n_feat": len(F), "n_trade": len(T), "days": int(T.date.nunique()),
        "tokens": int(F.symbol.nunique()), "quarters": qs,
        "from": F.date.min(), "to": F.date.max(),
        "bars": int(A.shape[0]*A.shape[1]),
        "direction": direc, "qtrs": quarters, "stops": stops, "grid": GRID,
        "fires": fires,
        "strong_n": int(strong.sum()), "strong_share": float(strong.mean()),
        "strong_big": float(T.big[strong].mean()),
        "rest_big": float(T.big[~strong].mean()),
        "model": M, "wf": wf, "family": fam, "n_cand": len(cand),
        "allpos": allpos, "ceil": float(ceil.mean()),
        "best_frac": float(cand[0][1].mean()/ceil.mean()),
        "cost": C,
    }
    (OUT_DIR / "finetune.json").write_text(
        json.dumps(payload, default=lambda o: o.item() if hasattr(o, "item") else str(o)))
    print(f"{len(F):,} spikes · {len(T):,} traded · {A.shape[0]*A.shape[1]:,} bars")
    print(f"strong {strong.sum()} ({strong.mean():.0%}) big-mover "
          f"{T.big[strong].mean():.1%} vs {T.big[~strong].mean():.1%}")
    print(f"model AUC {M['auc']:.3f} | best exit {cand[0][1].mean():+.2%}/trade "
          f"= {payload['best_frac']:.0%} of ceiling | {allpos}/{len(cand)} rules "
          f"positive every quarter")
    return 0


if __name__ == "__main__":
    sys.exit(main())
