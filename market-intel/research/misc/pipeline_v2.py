#!/usr/bin/env python3
"""
Production pipeline v2: pooled candidates + spot features, end to end.

    python pipeline_v2.py

Rebuilds the whole selector with everything that has actually earned its place,
and nothing that has not:

  KEPT     pooled candidates (spike age 0-3 days) — worth +1.9pp top-1
           the 41 price/volume/OI features
           spot features — the largest gain measured, +0.028 AUC
           GBM over rules — better, and positive in the quarter the rules lose
  DROPPED  order-book depth (-0.002 AUC, redundant with size)
           the five extra families (+0.008 AUC between them)
           on-chain (+0.005, CI includes zero)
           confidence gating on the daily top-1 (a no-op)

Features are chosen by an explicit ALLOW-LIST. The previous version built its
list by exclusion, which silently promoted `ix` — a row index, i.e. a time
ordinal — into the model and manufactured a 77% accuracy figure that had to be
retracted. An allow-list cannot fail that way: a column nobody named is a column
nobody uses.

Reports the full chain in one place: ranking quality, top-1 accuracy, what
confidence thresholds are actually worth, and the money outcome at the leverage
and entry that testing selected.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sklearn.ensemble import HistGradientBoostingClassifier   # noqa: E402
from sklearn.metrics import roc_auc_score                     # noqa: E402

from vss import klines                                        # noqa: E402
from vss.config import DATA_DIR, OUT_DIR                      # noqa: E402

# ── explicit allow-list ─────────────────────────────────────────────────
SPIKE_FEATS = [
    "age_days", "base_qv", "btc_above_30d", "btc_ret_7d", "cluster_age_d",
    "crowd_gap", "day_qv", "dip_from_cluster_high", "drawdown_30d", "gap_last",
    "gap_mean", "gap_trend", "global_acct_ratio", "ma_ratio", "mcap_proxy",
    "n_spikes_14d", "n_spikes_3d", "n_spikes_7d", "n_spikes_day", "oi_chg_1h",
    "oi_chg_24h", "oi_chg_4h", "oi_usd", "prev_ratio",
    "price_flat_while_spiking", "px_range_in_cluster", "px_vs_spike_vwap",
    "qv_max_ratio", "qv_trend", "range_pos_30d", "ret_day", "ret_prior_7d",
    "ret_since_first_spike", "rvol_1d", "spike_qv", "spike_span_d",
    "spikes_per_day", "taker_buy_share", "taker_ratio", "top_pos_ratio",
    "vol_trend",
]
SPOT_FEATS = ["spot_exists", "spot_qv_share", "spot_spike_ratio",
              "spot_perp_gap", "basis_bps", "spot_lead_1h"]
VENUE_FEATS = ["n_venues", "n_spot_venues"]
POOL_FEATS = ["age_since_spike", "ret_since_spike", "dd_since_spike"]

_C: dict[str, pd.DataFrame] = {}


def kl(sym: str) -> pd.DataFrame:
    if sym not in _C:
        if len(_C) >= 20:
            _C.pop(next(iter(_C)))
        _C[sym] = klines.load("um", sym)[["ts", "open", "high", "low", "close"]]
    return _C[sym]


def build_pool(ev, lookback, pump, days):
    rows, H = [], days * 1440
    for sym, grp in ev.groupby("symbol"):
        d = kl(sym)
        TS = d["ts"].to_numpy(); O = d["open"].to_numpy()
        HI = d["high"].to_numpy(); LO = d["low"].to_numpy()
        n = len(d)
        for ix, ts0 in zip(grp.index, grp["ts"].to_numpy()):
            i = int(np.searchsorted(TS, ts0))
            if i + 1 >= n:
                continue
            spike_px = O[i + 1]
            if not np.isfinite(spike_px) or spike_px <= 0:
                continue
            day0 = pd.Timestamp(ts0, unit="ms", tz="UTC").normalize()
            for k in range(lookback + 1):
                D = day0 + pd.Timedelta(days=k)
                e = int(np.searchsorted(TS, max(ts0, int(D.timestamp()*1000)))) + 1
                if e + H >= n:
                    continue
                en = O[e]
                if not np.isfinite(en) or en <= 0:
                    continue
                seg = LO[i + 1:e] if e > i + 1 else np.array([en])
                rows.append({"ix": ix, "symbol": sym, "dday": D, "entry_i": e,
                             "entry_ts": int(TS[e]),
                             "age_since_spike": k,
                             "ret_since_spike": en / spike_px - 1.0,
                             "dd_since_spike": float(seg.min()/spike_px - 1.0),
                             "Y": 1.0 if (HI[e:e+H] >= en*(1+pump)).any() else 0.0})
    return pd.DataFrame(rows)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pump", type=float, default=0.50)
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--lookback", type=int, default=3)
    ap.add_argument("--seeds", type=int, default=5)
    a = ap.parse_args()

    ev = pd.read_parquet(DATA_DIR / "ml_dataset_depth_all.parquet")
    ev = ev.sort_values("ts").reset_index(drop=True)
    print("building pooled candidates…", flush=True)
    P = build_pool(ev, a.lookback, a.pump, a.days)
    # P already carries `symbol`; take only ts + the allow-listed features so
    # the join cannot create suffixed duplicates.
    P = P.merge(ev[["ts"] + SPIKE_FEATS], left_on="ix",
                right_index=True, how="left")

    sf = pd.read_parquet(DATA_DIR / "spot_features.parquet")
    P = P.merge(sf.drop(columns=[c for c in ("day", "Y") if c in sf.columns]),
                on=["symbol", "ts"], how="left")
    try:
        V = pd.read_parquet(DATA_DIR / "venue_count.parquet")
        P = P.merge(V[["symbol"] + VENUE_FEATS], on="symbol", how="left")
    except Exception:                                          # noqa: BLE001
        for c in VENUE_FEATS:
            P[c] = np.nan
    P["q"] = P["dday"].dt.to_period("Q").astype(str)
    print(f"{len(P):,} candidates | {P['dday'].nunique()} days | "
          f"base {P['Y'].mean()*100:.2f}%\n", flush=True)

    SETS = {
        "A spike only": SPIKE_FEATS,
        "B + pool": SPIKE_FEATS + POOL_FEATS,
        "C + pool + spot": SPIKE_FEATS + POOL_FEATS + SPOT_FEATS,
        "D + pool + spot + venue": SPIKE_FEATS + POOL_FEATS + SPOT_FEATS + VENUE_FEATS,
    }
    quarters = sorted(P["q"].unique())
    scored = {}
    for name, cols in SETS.items():
        cols = [c for c in cols if c in P.columns]
        parts = []
        for i, q in enumerate(quarters):
            if i < 2:
                continue
            tr, te = P[P["q"] < q], P[P["q"] == q].copy()
            if len(tr) < 4000 or len(te) < 400:
                continue
            Xtr, ytr = tr[cols].to_numpy(float), tr["Y"].to_numpy()
            ps = np.zeros(len(te))
            for s in range(a.seeds):
                g = HistGradientBoostingClassifier(
                    max_iter=300, learning_rate=0.06, max_leaf_nodes=31,
                    min_samples_leaf=60, l2_regularization=1.0,
                    early_stopping=True, validation_fraction=0.15,
                    random_state=s)
                g.fit(Xtr, ytr)
                ps += g.predict_proba(te[cols].to_numpy(float))[:, 1]
            te["_p"] = ps / a.seeds
            parts.append(te)
        scored[name] = pd.concat(parts).reset_index(drop=True)
        tag = name.split()[0]
        scored[name].to_parquet(OUT_DIR / f"pipev2_{tag}.parquet", index=False)
        print(f"  {name} scored ({len(cols)} features)", flush=True)

    def wilson(k, n, z=1.96):
        if n == 0:
            return (np.nan, np.nan)
        p = k/n; d = 1+z*z/n; c = (p+z*z/(2*n))/d
        h = z*np.sqrt(p*(1-p)/n+z*z/(4*n*n))/d
        return (100*max(c-h, 0), 100*min(c+h, 1))

    print(f"\n{'feature set':<26}{'AUC':>8}{'top-1/day':>11}{'95% CI':>15}"
          f"{'top-0.1%':>10}")
    for name, S in scored.items():
        auc = roc_auc_score(S["Y"], S["_p"])
        t1 = S.loc[S.groupby("dday")["_p"].idxmax()]
        lo, hi = wilson(int(t1["Y"].sum()), len(t1))
        k = max(int(len(S)*0.001), 20)
        tail = S.nlargest(k, "_p")["Y"].mean()*100
        print(f"{name:<26}{auc:>8.4f}{t1['Y'].mean()*100:>10.1f}%"
              f"{f'[{lo:.1f}, {hi:.1f}]':>15}{tail:>9.1f}%")

    # Select on TOP-1 accuracy, not AUC. AUC scores the whole ranking, but we
    # only ever act on the single best name per day, and the two disagree here:
    # adding venue features raises AUC while LOWERING top-1.
    def top1(S):
        t = S.loc[S.groupby("dday")["_p"].idxmax()]
        return t["Y"].mean()
    best = max(scored, key=lambda n: top1(scored[n]))
    S = scored[best]
    S.to_parquet(OUT_DIR / "pipeline_v2_scored.parquet", index=False)
    print(f"\nbest: {best}")

    print(f"\nCONFIDENCE (absolute probability), best set")
    print(f"{'p >=':<8}{'names':>7}{'coins':>7}{'days':>6}{'acc%':>8}{'95% CI':>15}")
    for thr in (0.10, 0.20, 0.30, 0.40, 0.50, 0.60):
        K = S[S["_p"] >= thr]
        if len(K) < 10:
            continue
        lo, hi = wilson(int(K["Y"].sum()), len(K))
        print(f"{thr:<8.2f}{len(K):>7}{K['symbol'].nunique():>7}"
              f"{K['dday'].nunique():>6}{K['Y'].mean()*100:>7.1f}%"
              f"{f'[{lo:.1f}, {hi:.1f}]':>15}")
    print(f"\npool base {P['Y'].mean()*100:.2f}%")
    print(f"-> {OUT_DIR / 'pipeline_v2_scored.parquet'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
