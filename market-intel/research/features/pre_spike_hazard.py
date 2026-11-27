#!/usr/bin/env python3
"""
Can a spike be seen coming, minutes before it fires?

    python research/features/pre_spike_hazard.py

Everything in this project scores a spike AFTER it happens. This asks the prior
question: standing at some minute with no spike in progress, what is the chance
one fires in this symbol within the next 30 minutes, and can anything we can
compute move that number?

The arithmetic is brutal before any modelling. Roughly 25 spikes a day across
~490 symbols and 1,440 minutes is about 0.004% of symbol-minutes. A model with
a 20x lift still leaves under 1% precision, so the honest question is not "is
there signal" but "is there enough signal to be worth acting on".

Features are all backward-looking from the decision minute: realised
volatility, volume drift, range expansion, distance from recent extremes,
whether this symbol spiked earlier, and how active the whole market is right
now -- that last one because spikes visibly cluster in time.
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
MIN = 60_000
HORIZON = 30            # minutes ahead we are asking about
STRIDE = 7              # sample every Nth minute, to keep this tractable


def main() -> int:
    P = pd.read_csv(OUT_DIR / "prespike50.csv", usecols=["symbol", "ts"])
    spikes = {}
    for s, t in zip(P.symbol, P.ts):
        spikes.setdefault(s, set()).add(int(t)//MIN)
    # market-wide activity: how many spikes fired anywhere in each minute
    allm = pd.Series(sorted((P.ts//MIN).values)).value_counts()

    syms = [s for s in klines.stored_symbols("um") if s in spikes]
    rng = np.random.default_rng(0)
    rng.shuffle(syms)
    syms = syms[:70]
    rows = []
    for n, s in enumerate(syms, 1):
        try:
            d = klines.load("um", s)
        except Exception:                                       # noqa: BLE001
            continue
        if d is None or len(d) < 5000:
            continue
        d = d.tail(240*1440)                       # last ~8 months
        t = (d.ts.to_numpy()//MIN)
        C = d.close.to_numpy(float); H = d.high.to_numpy(float)
        L = d.low.to_numpy(float); V = d.volume.to_numpy(float)
        with np.errstate(divide="ignore", invalid="ignore"):
            lr = np.diff(np.log(np.where(C > 0, C, np.nan)), prepend=np.nan)
        sv = pd.Series(V)
        v30 = sv.rolling(30, min_periods=20).mean().to_numpy()
        v240 = sv.rolling(240, min_periods=120).mean().to_numpy()
        vol30 = pd.Series(lr).rolling(30, min_periods=20).std().to_numpy()
        vol240 = pd.Series(lr).rolling(240, min_periods=120).std().to_numpy()
        rng30 = (pd.Series(H).rolling(30, min_periods=20).max().to_numpy()
                 - pd.Series(L).rolling(30, min_periods=20).min().to_numpy())/C
        hi240 = pd.Series(H).rolling(240, min_periods=120).max().to_numpy()
        lo240 = pd.Series(L).rolling(240, min_periods=120).min().to_numpy()
        sp = spikes[s]
        idx = np.arange(300, len(t)-HORIZON-2, STRIDE)
        for i in idx:
            m = int(t[i])
            if m in sp:                            # skip minutes already spiking
                continue
            y = int(any((m+k) in sp for k in range(1, HORIZON+1)))
            if not np.isfinite(v240[i]) or v240[i] <= 0 or not np.isfinite(vol240[i]):
                continue
            prior = sum(1 for k in range(1, 1441) if (m-k) in sp)   # spiked today
            rows.append({
                "y": y, "sym": s, "m": m,
                "v_ratio": v30[i]/v240[i],
                "vol_ratio": vol30[i]/max(vol240[i], 1e-12),
                "rng30": rng30[i],
                "from_hi": C[i]/hi240[i] - 1,
                "from_lo": C[i]/lo240[i] - 1,
                "ret30": C[i]/C[i-30] - 1,
                "ret240": C[i]/C[i-240] - 1,
                "prior_spikes": prior,
                "mkt": float(allm.get(m, 0) + allm.get(m-1, 0) + allm.get(m-2, 0)),
                "hour": (m*60_000 // 3_600_000) % 24,
            })
        if n % 20 == 0:
            print(f"  {n}/{len(syms)} symbols, {len(rows)} samples", flush=True)
    R = pd.DataFrame(rows)
    R.to_parquet(OUT_DIR / "pre_spike_hazard.parquet")
    base = R.y.mean()
    print(f"\n{len(R):,} symbol-minutes, {int(R.y.sum())} followed by a spike within {HORIZON}m")
    print(f"base rate: {base*100:.4f}%  (1 in {1/base:,.0f})\n")

    feats = ["v_ratio", "vol_ratio", "rng30", "from_hi", "from_lo",
             "ret30", "ret240", "prior_spikes", "mkt", "hour"]
    R = R.sort_values("m")
    cut = int(len(R)*0.6)
    tr, te = R.iloc[:cut], R.iloc[cut:]
    m = HistGradientBoostingClassifier(max_depth=4, max_iter=250, learning_rate=0.06,
                                       min_samples_leaf=80, random_state=0)
    m.fit(tr[feats], tr.y)
    p = m.predict_proba(te[feats])[:, 1]
    print(f"=== can it be predicted? (train on the older 60%, test on the newer 40%) ===")
    print(f"  AUC {roc_auc_score(te.y, p):.4f}   test base rate {te.y.mean()*100:.4f}%")
    print()
    print(f"  {'take the top':<16}{'n':>8}{'precision':>12}{'lift':>8}{'recall':>9}")
    for q in (0.0001, 0.001, 0.01, 0.05):
        k = max(int(len(te)*q), 1)
        top = te.iloc[np.argsort(-p)[:k]]
        prec = top.y.mean()
        print(f"  {q*100:>6.2f}%{'':<9}{k:>8}{prec*100:>11.3f}%{prec/te.y.mean():>8.1f}x"
              f"{top.y.sum()/te.y.sum()*100:>8.1f}%")
    print()
    print("=== which signals carry it? (univariate AUC) ===")
    for f in feats:
        try:
            a = roc_auc_score(te.y, te[f])
        except Exception:                                       # noqa: BLE001
            continue
        print(f"  {f:<16}{max(a, 1-a):>8.4f}{'  (inverted)' if a < 0.5 else ''}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
