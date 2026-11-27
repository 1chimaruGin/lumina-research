#!/usr/bin/env python3
"""
Not "when will it spike" but "which coins are about to become live".

    python research/features/prespike_coinday.py

The minute-level test (pre_spike_hazard.py) says the firing minute is close to
unpredictable: AUC 0.63, best precision 0.28%. But that asks for timing we may
not need. The weaker, more useful question is whether a coin's slow state tells
us it is about to start producing spikes at all -- a watchlist, not a trigger.

One row per symbol-day. Features are the state as of the previous day's close
only. Label: does this symbol produce at least one 50x spike tomorrow?

This is the one framing with prior evidence behind it: super-pump tiers
separate hard on 30-day return (+9.5% / -1.0% / -6.6%) and on recent big days,
which are slow coin-level facts, not minute-level ones.
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import warnings
import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import roc_auc_score

from vss import klines
from vss.config import OUT_DIR

warnings.filterwarnings("ignore")
DAY = 86_400_000


def main() -> int:
    P = pd.read_csv(OUT_DIR / "prespike50.csv", usecols=["symbol", "ts", "qv"])
    P["day"] = P.ts // DAY
    spiked = set(zip(P.symbol, P.day))
    big = set(zip(P.symbol, P.day))  # any spike

    rows = []
    syms = klines.stored_symbols("um")
    for n, s in enumerate(syms, 1):
        try:
            d = klines.load("um", s)
        except Exception:                                       # noqa: BLE001
            continue
        if d is None or len(d) < 60*1440:
            continue
        d = d.tail(400*1440)
        d["day"] = d.ts // DAY
        g = d.groupby("day").agg(o=("open", "first"), h=("high", "max"),
                                 l=("low", "min"), c=("close", "last"),
                                 v=("volume", "sum"), qv=("quote_volume", "sum"))
        if len(g) < 40:
            continue
        g = g[g.c > 0]
        r = g.c.pct_change()
        f = pd.DataFrame({
            "day": g.index,
            "ret1": r,
            "ret7": g.c/g.c.shift(7) - 1,
            "ret30": g.c/g.c.shift(30) - 1,
            "best7": r.rolling(7).max(),
            "best30": r.rolling(30).max(),
            "vol30": r.rolling(30).std(),
            "qv7": g.qv.rolling(7).mean(),
            "qv_ratio": g.qv.rolling(3).mean()/g.qv.rolling(30).mean(),
            "rng1": (g.h - g.l)/g.c,
            "from_hi30": g.c/g.h.rolling(30).max() - 1,
            "from_lo30": g.c/g.l.rolling(30).min() - 1,
            "spiked_30d": [sum(1 for k in range(1, 31) if (s, dd-k) in big) for dd in g.index],
            "spiked_7d": [sum(1 for k in range(1, 8) if (s, dd-k) in big) for dd in g.index],
        })
        f["sym"] = s
        # label: spike TOMORROW, features as of today's close
        f["y"] = [int((s, dd+1) in spiked) for dd in g.index]
        rows.append(f)
        if n % 100 == 0:
            print(f"  {n}/{len(syms)} symbols", flush=True)

    R = pd.concat(rows, ignore_index=True).dropna()
    R = R[R.qv7 > 3e5]                      # only coins big enough to qualify
    R = R.sort_values("day")
    print(f"\n{len(R):,} symbol-days, {int(R.y.sum())} followed by a spike tomorrow")
    print(f"base rate: {R.y.mean()*100:.2f}%\n")

    feats = ["ret1", "ret7", "ret30", "best7", "best30", "vol30", "qv_ratio",
             "rng1", "from_hi30", "from_lo30", "spiked_30d", "spiked_7d"]
    cut = int(len(R)*0.6)
    tr, te = R.iloc[:cut], R.iloc[cut:]
    m = HistGradientBoostingClassifier(max_depth=4, max_iter=300, learning_rate=0.05,
                                       min_samples_leaf=60, random_state=0)
    m.fit(tr[feats], tr.y)
    p = m.predict_proba(te[feats])[:, 1]
    print("=== will this coin spike tomorrow? (older 60% train / newer 40% test) ===")
    print(f"  AUC {roc_auc_score(te.y, p):.4f}   test base rate {te.y.mean()*100:.2f}%\n")
    print(f"  {'take the top':<14}{'n/day':>8}{'precision':>12}{'lift':>8}{'recall':>9}")
    ndays = te.day.nunique()
    for q in (0.005, 0.02, 0.05, 0.10, 0.25):
        k = max(int(len(te)*q), 1)
        top = te.iloc[np.argsort(-p)[:k]]
        print(f"  {q*100:>5.1f}%{'':<8}{k/ndays:>8.1f}{top.y.mean()*100:>11.2f}%"
              f"{top.y.mean()/te.y.mean():>8.2f}x{top.y.sum()/te.y.sum()*100:>8.1f}%")
    print("\n=== which signals carry it? (univariate AUC) ===")
    for f_ in feats:
        a = roc_auc_score(te.y, te[f_])
        print(f"  {f_:<14}{max(a, 1-a):>8.4f}{'  (inverted)' if a < 0.5 else ''}")

    # does it help the thing we actually trade: does the coin produce a WINNER?
    print("\n=== same question, but only spikes that went on to run ===")
    print("  (needs the scored table; skipped if absent)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
