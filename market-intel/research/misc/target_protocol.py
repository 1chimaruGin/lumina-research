#!/usr/bin/env python3
"""
Was q90 actually better, or did I pick the winner after seeing the answers?

    python target_protocol.py

Every variant in superpump_study.py was walk-forward and causal, so no single
score saw its own future. But the CHOICE between about twenty variants was made
by looking at the whole test period at once, which is its own kind of fitting.
With that many candidates, the best one is partly the luckiest one, and it will
regress when it meets fresh data.

So the choice is made under a protocol instead:

  CHOOSE   2025-12 .. 2026-04   rank the variants here, and only here
  HOLDOUT  2026-05 .. 2026-09   never consulted for the choice; the number
                                reported for the winner is its number here

Plus the check that matters more than either: is the RANKING itself stable
month to month? If q90 wins in four months and loses in four, the choice is
noise no matter which window it is made on, and the honest answer is to stop
choosing and average.
"""

from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import json
import warnings

import numpy as np
import pandas as pd
from sklearn.ensemble import (HistGradientBoostingClassifier,
                              HistGradientBoostingRegressor)

from improve_models import wilson
from rank_harness import FIRST_TEST, GB, load
from rank_live import LIVE
from vss.config import OUT_DIR

warnings.filterwarnings("ignore")
CHOOSE_END = "2026-05"          # CHOOSE is < this, HOLDOUT is >=
BIG = 0.20


def walk(P, feats, kind, q=None, cap=None, cut=None):
    s = pd.Series(np.nan, index=P.index, dtype=float)
    for m in sorted(x for x in P.month.unique() if x >= FIRST_TEST):
        tr, te = P.month < m, P.month == m
        if tr.sum() < 500:
            continue
        use = [f for f in feats if P.loc[tr, f].nunique(dropna=True) > 1]
        X, Xte = P.loc[tr, use], P.loc[te, use]
        y = P.loc[tr, "peak"]
        if cap is not None:
            y = y.clip(upper=cap)
        if kind == "clf":
            yb = (y >= cut).astype(int)
            if yb.nunique() < 2:
                continue
            s[te] = HistGradientBoostingClassifier(**GB).fit(X, yb).predict_proba(Xte)[:, 1]
        else:
            kw = dict(GB)
            if q is not None:
                kw.update(loss="quantile", quantile=q)
            s[te] = HistGradientBoostingRegressor(**kw).fit(X, np.log1p(y)).predict(Xte)
    return s


def top_rate(D, col, q=0.99, big=BIG):
    """Causal top slice: the threshold comes from months before the one judged."""
    keep = []
    for m in sorted(D.month.unique()):
        pri = D[D.month < m]
        if len(pri) < 800:
            continue
        keep.append(D[(D.month == m) & (D[col] >= pri[col].quantile(q))])
    K = pd.concat(keep) if keep else D.iloc[:0]
    if not len(K):
        return None
    k = int((K.peak >= big).sum())
    lo, hi = wilson(k, len(K))
    return {"n": int(len(K)), "rate": k/len(K), "lo": lo, "hi": hi}


def main() -> int:
    P = load("50x")
    feats = [f for f in LIVE if f in P.columns]
    T = P[P.month >= FIRST_TEST].copy()

    CAND = {
        "q90 (v3 shipped)": dict(kind="reg", q=0.90),
        "q75":              dict(kind="reg", q=0.75),
        "log uncapped":     dict(kind="reg"),
        "log cap+100 (v2)": dict(kind="reg", cap=1.0),
        "raw peak":         dict(kind="reg", cap=None),
        "P(>=20%) direct":  dict(kind="clf", cut=0.20),
        "P(>=30%) direct":  dict(kind="clf", cut=0.30),
    }
    for name, kw in CAND.items():
        T[name] = walk(P, feats, **kw)[T.index]

    C = T[T.month < CHOOSE_END]
    H = T[T.month >= CHOOSE_END]
    print(f"\n  CHOOSE  {C.month.min()}..{C.month.max()}  {len(C)} spikes")
    print(f"  HOLDOUT {H.month.min()}..{H.month.max()}  {len(H)} spikes")
    print(f"  base P(peak>=20%): choose {(C.peak >= BIG).mean():.2%}, "
          f"holdout {(H.peak >= BIG).mean():.2%}\n")

    print(f"  {'variant':<20}{'CHOOSE top1%':>14}{'HOLDOUT top1%':>16}{'holdout CI':>16}")
    rows = {}
    for name in CAND:
        c = top_rate(C, name)
        h = top_rate(H, name)
        rows[name] = {"choose": c, "holdout": h}
        cs = f"{c['rate']:.1%} (n={c['n']})" if c else "—"
        hs = f"{h['rate']:.1%} (n={h['n']})" if h else "—"
        ci = f"[{h['lo']:.0%}, {h['hi']:.0%}]" if h else ""
        print(f"  {name:<20}{cs:>14}{hs:>16}{ci:>16}")

    ranked = sorted((k for k in CAND if rows[k]["choose"]),
                    key=lambda k: -rows[k]["choose"]["rate"])
    win = ranked[0]
    print(f"\n  chosen on CHOOSE alone: {win}")
    if rows[win]["holdout"]:
        h = rows[win]["holdout"]
        print(f"  its HOLDOUT number: {h['rate']:.1%} [{h['lo']:.0%}, {h['hi']:.0%}] "
              f"on n={h['n']}")
        best_h = max((k for k in CAND if rows[k]["holdout"]),
                     key=lambda k: rows[k]["holdout"]["rate"])
        print(f"  best ON holdout (not choosable): {best_h} "
              f"{rows[best_h]['holdout']['rate']:.1%}")
        spread = [rows[k]["holdout"]["rate"] for k in CAND if rows[k]["holdout"]]
        print(f"  spread across all variants on holdout: "
              f"{min(spread):.1%} .. {max(spread):.1%}  "
              f"(if this is narrow, the choice barely matters)")

    print("\n  RANKING STABILITY — top-1% >=20% rate by month")
    months = sorted(T.month.unique())
    hdr = "".join(f"{m[-2:]:>7}" for m in months)
    print(f"  {'variant':<20}{hdr}")
    winsby = {k: 0 for k in CAND}
    for name in CAND:
        cells, vals = "", {}
        for m in months:
            r = top_rate(T[T.month <= m], name) if False else None
            Mo = T[T.month == m]
            pri = T[T.month < m]
            if len(pri) < 800 or not len(Mo):
                cells += f"{'-':>7}"
                continue
            K = Mo[Mo[name] >= pri[name].quantile(0.99)]
            v = (K.peak >= BIG).mean() if len(K) else np.nan
            vals[m] = v
            cells += f"{v:>7.0%}" if v == v else f"{'-':>7}"
        print(f"  {name:<20}{cells}")
        rows[name]["by_month"] = {m: (None if v != v else float(v))
                                  for m, v in vals.items()}
    for m in months:
        best, bv = None, -1
        for name in CAND:
            v = rows[name].get("by_month", {}).get(m)
            if v is not None and v > bv:
                best, bv = name, v
        if best:
            winsby[best] += 1
    print("\n  months won: " + ", ".join(f"{k} {v}" for k, v in
                                         sorted(winsby.items(), key=lambda x: -x[1])))

    (OUT_DIR / "target_protocol.json").write_text(
        json.dumps(rows, indent=1, default=float))
    print(f"\n  wrote {OUT_DIR / 'target_protocol.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
