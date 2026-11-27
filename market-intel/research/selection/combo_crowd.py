#!/usr/bin/env python3
"""
§4.16 (pre-registered): COMBO selector (7-day q90 on BASE+POS-strict) and the
CROWD filter (skip pool spikes with pre-spike taker buying above the prior months'
80th percentile, refill to equal trades), on A and on COMBO. Sep 2026 = forward month.

    python research/selection/combo_crowd.py
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import json
import warnings

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor

from live.model import PARAMS, BIG_QUANTILE
from research.selection.horizon_selector import boot_diff
from research.selection.positioning import BASE, STRICT, features
from vss.config import OUT_DIR

warnings.filterwarnings("ignore")
WARM, POOL, WEEK, DAY = 3, 0.85, 7*86_400_000, 86_400_000
CROWD_Q = 0.80
FORWARD = "2026-09"


def wf(R, cols, target, embargo, months):
    s = pd.Series(np.nan, index=R.index)
    for j, M in enumerate(months):
        if j < WARM:
            continue
        m0 = pd.Timestamp(M + "-01", tz="UTC").value // 10**6
        tr = R[(R.ts + embargo <= m0) & R[target].notna()]; te = R.index[R.month == M]
        m = HistGradientBoostingRegressor(loss="quantile", quantile=BIG_QUANTILE, **PARAMS).fit(tr[cols].astype(float), tr[target])
        s[te] = m.predict(R.loc[te, cols].astype(float))
    return s


def crowd_pool(G, pkey, months_all, R):
    """equal-count pool per month: top-ranked by pkey after dropping crowded spikes (threshold from prior months' pools)."""
    out = []
    for M, g in G.groupby("month"):
        n_slots = int((g[pkey] >= POOL).sum())
        prior = R[(R.month < M) & (R[pkey] >= POOL) & R.pos_taker_1h.notna()]
        thr = prior.pos_taker_1h.quantile(CROWD_Q) if len(prior) >= 200 else np.inf
        keep = g[~(g.pos_taker_1h > thr)].sort_values(pkey, ascending=False).head(n_slots)
        out.append(keep)
    return pd.concat(out) if out else G.iloc[:0]


def main() -> int:
    R = pd.read_parquet(OUT_DIR / "backfill_spikes.parquet")
    R = R[R[BASE].notna().mean(axis=1) > 0.5].sort_values("ts").reset_index(drop=True)
    R = R.join(features(R))
    S = pd.read_parquet(OUT_DIR / "sel_spikes.parquet").set_index("rid")
    R = R.join(S[["peak7", "full7"]])
    R["y_A"] = np.log1p(R.max_gain.clip(lower=0)); R["y_C"] = np.where(R.full7 == True, np.log1p(R.peak7), np.nan)
    months = sorted(R.month.unique())
    R["s_A"] = wf(R, BASE, "y_A", DAY, months)
    R["s_COMBO"] = wf(R, BASE + STRICT, "y_C", WEEK, months)
    for k in ("A", "COMBO"):
        R[f"p_{k}"] = R.groupby("month")[f"s_{k}"].rank(pct=True)
    O = pd.read_parquet(OUT_DIR / "horizon_selector_rows.parquet")[["symbol", "ts", "agent", "trl", "brk", "big50_7d"]]
    E = R.merge(O, on=["symbol", "ts"], how="inner")
    E = E[E[["p_A", "p_COMBO"]].notna().all(axis=1)].copy()
    E["year"] = np.where(E.month < "2026-01", "2024-25", np.where(E.month == FORWARD, "forward", "2026"))
    E["day"] = E.ts // 86_400_000
    print(f"evaluation: {len(E):,} spikes {E.month.min()}..{E.month.max()} (forward month {FORWARD}: {(E.year=='forward').sum()} spikes, "
          f"taker coverage {E[E.year=='forward'].pos_taker_1h.notna().mean()*100:.0f}%)")
    res = {}; f = lambda b: f"{b[0]*100:+.2f}pp [{b[1]*100:+.2f},{b[2]*100:+.2f}]"
    for y in ("2024-25", "2026", "pooled", "forward"):
        G = E[E.year != "forward"] if y == "pooled" else E[E.year == y]
        pools = {"A": G[G.p_A >= POOL], "COMBO": G[G.p_COMBO >= POOL],
                 "A+CROWD": crowd_pool(G, "p_A", months, E), "COMBO+CROWD": crowd_pool(G, "p_COMBO", months, E)}
        aday = pools["A"].groupby("day").agent.agg(["sum", "size"])
        print(f"\n=== {y} ===\n  {'pool':<13}{'n':>6}{'agent':>9}{'TRAIL15':>9}{'bracket':>9}{'+50%/7d':>9}{'overlap A':>11}   agent vs A")
        for k, P in pools.items():
            b = boot_diff(aday, P.groupby("day").agent.agg(["sum", "size"])) if k != "A" else (0.0, 0.0, 0.0)
            ov = len(set(P.index) & set(pools["A"].index))/max(len(P), 1)
            res[f"{y}|{k}"] = {"n": int(len(P)), "agent": float(P.agent.mean()), "trail": float(P.trl.mean()), "bracket": float(P.brk.mean()),
                               "big50": float(P.big50_7d.mean()), "overlap_A": ov, "agent_vs_A": b}
            print(f"  {k:<13}{len(P):>6}{P.agent.mean()*100:>+8.2f}%{P.trl.mean()*100:>+8.2f}%{P.brk.mean()*100:>+8.2f}%"
                  f"{P.big50_7d.mean()*100:>8.1f}%{ov*100:>10.0f}%   {f(b) if k != 'A' else '—'}")
    v = {}
    v["COMBO"] = "ADOPT" if res["pooled|COMBO"]["agent_vs_A"][1] > 0 and all(res[f"{y}|COMBO"]["agent_vs_A"][0] >= 0 for y in ("2024-25", "2026")) else "KEEP A"
    for k in ("A+CROWD", "COMBO+CROWD"):
        v[k] = "ADOPT" if (res[f"pooled|{k}"]["agent_vs_A"][1] > 0 and all(res[f"{y}|{k}"]["agent_vs_A"][0] >= 0.002 for y in ("2024-25", "2026"))
                           and res[f"forward|{k}"]["agent_vs_A"][0] > 0) else "REJECT"
    res["verdict"] = v
    print("\nVERDICT", v)
    (OUT_DIR / "combo_crowd.json").write_text(json.dumps(res, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
