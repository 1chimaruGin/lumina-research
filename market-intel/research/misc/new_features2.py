#!/usr/bin/env python3
"""
The same five families, rebuilt so nothing is measured after the decision.

    python new_features2.py

A first pass gave PERSISTENCE +0.172 AUC, which was look-ahead: it measured
volume in the 1440 bars AFTER the spike, and at spike+1 you cannot see them.

The idea is still sound, though — it just belongs in the POOLED design. A
candidate whose spike was k days ago has k days of post-spike tape that are
genuinely observable at the decision. So persistence is computed only over
[spike, decision day], is undefined for same-day candidates, and can never
reach past the entry bar.

COIN HISTORY had a subtler version of the same fault: a prior spike's outcome is
not known until DAYS after it, so counting a spike from three days ago as a
known pump is peeking. Prior events now count only once their own outcome window
has closed before the current decision day.

BREADTH was already built this way and measured nothing (-0.0003). CLOCK and
ANATOMY are measured at the spike and were never at risk.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sklearn.ensemble import HistGradientBoostingClassifier   # noqa: E402
from sklearn.metrics import roc_auc_score                     # noqa: E402

from vss import klines                                        # noqa: E402

_C: dict[str, pd.DataFrame] = {}


def kl(sym: str) -> pd.DataFrame:
    """Local loader — profit_eval's cache omits quote_volume, which is needed
    here for the persistence family."""
    if sym not in _C:
        if len(_C) >= 20:
            _C.pop(next(iter(_C)))
        _C[sym] = klines.load("um", sym)[
            ["ts", "open", "high", "low", "close", "quote_volume"]]
    return _C[sym]

from vss.config import DATA_DIR, OUT_DIR                      # noqa: E402

PUMP, DAYS, LOOKBACK = 0.50, 7, 3
H = DAYS * 1440
df = pd.read_parquet(DATA_DIR / "ml_dataset_depth_all.parquet")
df = df.sort_values("ts").reset_index(drop=True)
print(f"{len(df):,} spike events -> pooled candidates", flush=True)

rows = []
for sym, grp in df.groupby("symbol"):
    d = kl(sym)
    TS = d["ts"].to_numpy(); O = d["open"].to_numpy(); HI = d["high"].to_numpy()
    LO = d["low"].to_numpy(); CL = d["close"].to_numpy()
    QV = d["quote_volume"].to_numpy(dtype=float)
    n = len(d)
    for ix, ts0 in zip(grp.index, grp["ts"].to_numpy()):
        i = int(np.searchsorted(TS, ts0))
        if i < 1500 or i + 1 >= n:
            continue
        base_qv = np.nanmean(QV[i - 1440:i])
        spike_px = O[i + 1]
        if not np.isfinite(spike_px) or spike_px <= 0 or not base_qv > 0:
            continue
        day0 = pd.Timestamp(ts0, unit="ms", tz="UTC").normalize()
        thr = np.nanmedian(QV[i - 1440:i]) * 5
        w = QV[max(i - 30, 0):i + 1]
        rng = HI[i] - LO[i]
        for k in range(LOOKBACK + 1):
            D = day0 + pd.Timedelta(days=k)
            e = int(np.searchsorted(TS, max(ts0, int(D.timestamp() * 1000)))) + 1
            if e + H >= n:
                continue
            en = O[e]
            if not np.isfinite(en) or en <= 0:
                continue
            # persistence over [spike, entry) ONLY — never past the decision
            span = QV[i + 1:e]
            pers = (np.nansum(span) / (base_qv * len(span))
                    if len(span) > 0 else np.nan)
            half = len(span) // 2
            decay = (np.nansum(span[half:]) / max(np.nansum(span[:half]), 1e-9)
                     if half > 0 else np.nan)
            seg_lo = LO[i + 1:e] if e > i + 1 else np.array([en])
            rows.append({
                "ix": ix, "symbol": sym, "dday": D, "entry_i": e,
                "age_since_spike": k,
                "ret_since_spike": en / spike_px - 1.0,
                "dd_since_spike": float(seg_lo.min() / spike_px - 1.0),
                "vol_persist": pers, "vol_decay": decay,
                "spike_bars": float(np.nansum(w >= thr)) if np.isfinite(thr) else np.nan,
                "spike_px_move": CL[i] / O[i] - 1.0 if O[i] > 0 else np.nan,
                "spike_close_pos": (CL[i] - LO[i]) / rng if rng > 0 else 0.5,
                "spike_hour": pd.Timestamp(ts0, unit="ms", tz="UTC").hour,
                "spike_dow": pd.Timestamp(ts0, unit="ms", tz="UTC").dayofweek,
                "resolve_day": int((ts0 // 86_400_000)) + DAYS,
                "dayi": int(D.timestamp() // 86400),
                "Y": 1.0 if (HI[e:e + H] >= en * (1 + PUMP)).any() else 0.0,
            })
P = pd.DataFrame(rows)
print(f"{len(P):,} candidates | base {P['Y'].mean()*100:.2f}%", flush=True)

# coin history: prior spikes of this coin whose outcome CLOSED before this day
P = P.sort_values(["symbol", "dayi"]).reset_index(drop=True)
hist_n, hist_p = np.zeros(len(P)), np.zeros(len(P))
for sym, g in P.groupby("symbol"):
    idx = g.index.to_numpy()
    dayi = g["dayi"].to_numpy(); rd = g["resolve_day"].to_numpy()
    y = g["Y"].to_numpy()
    order = np.argsort(rd)
    rd_s, y_s = rd[order], y[order]
    csum = np.cumsum(y_s)
    for j, di in enumerate(dayi):
        m = np.searchsorted(rd_s, di, side="left")   # resolved strictly before
        hist_n[idx[j]] = m
        hist_p[idx[j]] = csum[m - 1] if m > 0 else 0.0
P["coin_prior_resolved"] = hist_n
P["coin_prior_pumps"] = hist_p
P["coin_pump_rate"] = P["coin_prior_pumps"] / P["coin_prior_resolved"].replace(0, np.nan)

# breadth: pumps already known on this decision day
agg = P.groupby("resolve_day")["Y"].agg(["sum", "count"])
full = agg.reindex(range(int(P.dayi.min()) - 20, int(P.dayi.max()) + 2),
                   fill_value=0).rolling(7, min_periods=1).sum()
P["breadth_pumps_7d"] = P["dayi"].map(full["sum"]).astype(float)
P["breadth_rate_7d"] = (P["dayi"].map(full["sum"])
                        / P["dayi"].map(full["count"]).replace(0, np.nan))

P = P.merge(df, left_on="ix", right_index=True, suffixes=("", "_ev"))
P["q"] = P["dday"].dt.to_period("Q").astype(str)

FAMILIES = {
    "PERSISTENCE": ["vol_persist", "vol_decay"],
    "COIN HISTORY": ["coin_prior_resolved", "coin_prior_pumps", "coin_pump_rate"],
    "BREADTH": ["breadth_pumps_7d", "breadth_rate_7d"],
    "CLOCK": ["spike_hour", "spike_dow"],
    "ANATOMY": ["spike_bars", "spike_px_move", "spike_close_pos"],
}
DROP = {"symbol", "day", "ts", "up_first", "pumped", "peak", "trough", "mult",
        "entry", "win", "q", "chain", "base", "excess_peak", "pumped_excess",
        "btc_fwd", "Y", "dayi", "ix", "entry_i", "resolve_day", "dday"}
NEW = [c for f in FAMILIES.values() for c in f]
BASE = [c for c in P.columns if c not in DROP and c not in NEW
        and pd.api.types.is_numeric_dtype(P[c])]
print(f"{len(BASE)} baseline (incl. age/ret/dd since spike) | {len(NEW)} new\n",
      flush=True)
quarters = sorted(P["q"].unique())


def wf(cols):
    ps, ys = [], []
    for i, q in enumerate(quarters):
        if i < 2:
            continue
        tr, te = P[P["q"] < q], P[P["q"] == q]
        if len(tr) < 4000 or len(te) < 400:
            continue
        g = HistGradientBoostingClassifier(
            max_iter=250, learning_rate=0.06, max_leaf_nodes=31,
            min_samples_leaf=60, l2_regularization=1.0,
            early_stopping=True, validation_fraction=0.15, random_state=0)
        g.fit(tr[cols].to_numpy(float), tr["Y"].to_numpy())
        ps.append(g.predict_proba(te[cols].to_numpy(float))[:, 1])
        ys.append(te["Y"].to_numpy())
    y = np.concatenate(ys); p = np.concatenate(ps)
    return roc_auc_score(y, p), y, p


b, y0, p0 = wf(BASE)
print(f"{'family':<16}{'AUC':>9}{'delta':>9}   top-1%-of-pool precision")
def prec(p, y, frac=0.01):
    k = max(int(len(p) * frac), 20)
    idx = np.argsort(p)[::-1][:k]
    return y[idx].mean() * 100
print(f"{'baseline':<16}{b:>9.4f}{'':>9}   {prec(p0,y0):.1f}%")
rows = [{"family": "baseline", "auc": b, "delta": 0.0, "prec1": prec(p0, y0)}]
for name, cols in FAMILIES.items():
    v, y, p = wf(BASE + cols)
    print(f"{name:<16}{v:>9.4f}{v-b:>+9.4f}   {prec(p,y):.1f}%", flush=True)
    rows.append({"family": name, "auc": v, "delta": v - b, "prec1": prec(p, y)})
v, y, p = wf(BASE + NEW)
print(f"{'ALL NEW':<16}{v:>9.4f}{v-b:>+9.4f}   {prec(p,y):.1f}%")
rows.append({"family": "ALL NEW", "auc": v, "delta": v - b, "prec1": prec(p, y)})
pd.DataFrame(rows).to_csv(OUT_DIR / "new_features2.csv", index=False)
print(f"\npool base rate {P['Y'].mean()*100:.2f}%")
print(f"-> {OUT_DIR / 'new_features2.csv'}")
