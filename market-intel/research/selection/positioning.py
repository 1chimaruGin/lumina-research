#!/usr/bin/env python3
"""
Positioning at the spike as scorer inputs (RESEARCH.md §4.15, pre-registered).

    python research/selection/positioning.py          # writes out/positioning.json, out/pos_features.parquet

POS-strict uses only 5-min metrics rows that CLOSED before the spike bar opened (a row
stamped t covers [t, t+5 min), so stamp <= spike - 5 min; corrected 2026-10-19 -- the first
run used stamp <= spike and so saw up to ~4 min past entry); POS-near adds the first row
after the spike bar closes (up to ~4 min
after entry -- optimistic historically, reported only). Arms: A vs A+POS-strict vs
A+POS-near, same monthly walk-forward q90 as the live scorer, pool = within-month
pct >= 0.85; agent / trail / bracket outcomes from the §4.14 cache.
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
from predict5 import FEATS
from research.selection.horizon_selector import boot_diff
from vss.config import DATA_DIR, OUT_DIR

warnings.filterwarnings("ignore")
BASE = FEATS + ["same_min", "same_5min"]
STRICT = ["pos_log_oi", "pos_oi_qv", "pos_doi_1h", "pos_doi_4h", "pos_doi_24h", "pos_top_pos", "pos_top_acct",
          "pos_glob", "pos_dglob_24h", "pos_taker", "pos_taker_1h"]
NEAR = ["pos_doi_spike", "pos_taker_spike", "pos_dglob_spike"]
MIN5, H = 5*60_000, 3_600_000
WARM, POOL, LAST_MONTH = 3, 0.85, "2026-08"


def features(R: pd.DataFrame) -> pd.DataFrame:
    cache = OUT_DIR / "pos_features.parquet"
    if cache.exists():
        F = pd.read_parquet(cache)
        if len(F) == len(R):
            print("positioning features from cache"); return F
    out = pd.DataFrame(index=R.index, columns=STRICT + NEAR, dtype=float)
    for k, (sym, g) in enumerate(R.groupby("symbol"), 1):
        p = DATA_DIR / "metrics" / "um" / f"{sym}-metrics.parquet"
        if not p.exists():
            continue
        m = pd.read_parquet(p).sort_values("ts").drop_duplicates("ts").reset_index(drop=True)
        t = m.ts.to_numpy(); oi = m.oi.to_numpy(float); oiu = m.oi_usd.to_numpy(float)
        tp, ta, gl, tk = (m[c].to_numpy(float) for c in ("top_pos_ratio", "top_acct_ratio", "global_acct_ratio", "taker_ratio"))

        def at(ts, side="before", tol=2*MIN5):
            """index of the last snapshot <= ts (before) or the first >= ts (after), within tol."""
            if side == "before":
                j = np.searchsorted(t, ts, side="right") - 1
                return j if j >= 0 and ts - t[j] <= tol else None
            j = np.searchsorted(t, ts, side="left")
            return j if j < len(t) and t[j] - ts <= tol else None

        for i, ts, qv60 in zip(g.index, g.ts.to_numpy(), g.qv60_prev.to_numpy(float)):
            # a metrics row stamped t covers [t, t+5 min) (checked against minute bars, 2026-10-19):
            # the last row fully closed before the spike bar opens is stamped <= ts - 5 min
            j0 = at(ts - MIN5)
            if j0 is None:
                continue
            r = {"pos_log_oi": np.log1p(oiu[j0]), "pos_oi_qv": np.log1p(oiu[j0]/max(qv60, 1.0)),
                 "pos_top_pos": tp[j0], "pos_top_acct": ta[j0], "pos_glob": gl[j0], "pos_taker": tk[j0]}
            for name, back in (("pos_doi_1h", H), ("pos_doi_4h", 4*H), ("pos_doi_24h", 24*H)):
                jb = at(t[j0] - back)
                r[name] = oi[j0]/oi[jb] - 1 if jb is not None and oi[jb] > 0 else np.nan
            jb = at(t[j0] - 24*H)
            r["pos_dglob_24h"] = gl[j0] - gl[jb] if jb is not None else np.nan
            a = np.searchsorted(t, t[j0] - H, side="right")
            r["pos_taker_1h"] = float(np.nanmean(tk[a:j0+1])) if j0 + 1 > a else np.nan
            j1 = at(ts + 60_000, "after", tol=MIN5 + 60_000)      # first snapshot after the spike bar closes
            if j1 is not None and j1 > j0:
                r["pos_doi_spike"] = oi[j1]/oi[j0] - 1 if oi[j0] > 0 else np.nan
                r["pos_taker_spike"] = tk[j1]; r["pos_dglob_spike"] = gl[j1] - gl[j0]
            out.loc[i, list(r)] = list(r.values())
        if k % 100 == 0:
            print(f"  {k} symbols", flush=True)
    out.to_parquet(cache)
    return out


def wf(R, cols, months):
    s = pd.Series(np.nan, index=R.index)
    for j, M in enumerate(months):
        if j < WARM:
            continue
        m0 = pd.Timestamp(M + "-01", tz="UTC").value // 10**6
        tr = R[(R.ts + 86_400_000 <= m0)]; te = R.index[R.month == M]
        m = HistGradientBoostingRegressor(loss="quantile", quantile=BIG_QUANTILE, **PARAMS)
        m.fit(tr[cols].astype(float), np.log1p(tr.max_gain.clip(lower=0)))
        s[te] = m.predict(R.loc[te, cols].astype(float))
    return s


def main() -> int:
    R = pd.read_parquet(OUT_DIR / "backfill_spikes.parquet")
    R = R[R[BASE].notna().mean(axis=1) > 0.5].sort_values("ts").reset_index(drop=True)
    F = features(R); R = R.join(F)
    print("feature coverage:", {c: round(float(R[c].notna().mean()), 2) for c in STRICT[:3] + NEAR[:1]})
    O = pd.read_parquet(OUT_DIR / "horizon_selector_rows.parquet")[["symbol", "ts", "agent", "trl", "brk", "big50_7d"]]
    months = sorted(R.month.unique())
    arms = {"A": BASE, "A+POS-strict": BASE + STRICT, "A+POS-near": BASE + STRICT + NEAR}
    for k, cols in arms.items():
        print(f"  scoring {k} ({len(cols)} inputs)", flush=True)
        R[f"s_{k}"] = wf(R, cols, months)
        R[f"p_{k}"] = R.groupby("month")[f"s_{k}"].rank(pct=True)
    E = R.merge(O, on=["symbol", "ts"], how="inner")
    E = E[(E.month <= LAST_MONTH) & E[[f"p_{k}" for k in arms]].notna().all(axis=1)].copy()
    E["year"] = np.where(E.month < "2026-01", "2024-25", "2026"); E["day"] = E.ts // 86_400_000
    print(f"evaluation: {len(E):,} spikes {E.month.min()}..{E.month.max()}")
    res = {}; f = lambda b: f"{b[0]*100:+.2f}pp [{b[1]*100:+.2f},{b[2]*100:+.2f}]"
    for y in ("2024-25", "2026", "pooled"):
        G = E if y == "pooled" else E[E.year == y]
        pools = {k: G[G[f"p_{k}"] >= POOL] for k in arms}
        aday = pools["A"].groupby("day").agent.agg(["sum", "size"])
        print(f"\n=== {y} ===\n  {'pool':<14}{'n':>6}{'agent':>9}{'TRAIL15':>9}{'bracket':>9}{'+50%/7d':>9}{'overlap A':>11}   agent vs A")
        for k, P in pools.items():
            b = boot_diff(aday, P.groupby("day").agent.agg(["sum", "size"])) if k != "A" else (0.0, 0.0, 0.0)
            ov = len(set(P.index) & set(pools["A"].index))/max(len(P), 1)
            res[f"{y}|{k}"] = {"n": int(len(P)), "agent": float(P.agent.mean()), "trail": float(P.trl.mean()), "bracket": float(P.brk.mean()),
                               "big50": float(P.big50_7d.mean()), "overlap_A": ov, "agent_vs_A": b}
            print(f"  {k:<14}{len(P):>6}{P.agent.mean()*100:>+8.2f}%{P.trl.mean()*100:>+8.2f}%{P.brk.mean()*100:>+8.2f}%"
                  f"{P.big50_7d.mean()*100:>8.1f}%{ov*100:>10.0f}%   {f(b) if k != 'A' else '—'}")
    # descriptive: inside the A pool, agent EV by quintile of the main positioning reads
    PA = E[E.p_A >= POOL]
    print("\n=== inside the A pool: agent EV by quintile (descriptive) ===")
    res["quintiles"] = {}
    for c in ("pos_doi_24h", "pos_doi_1h", "pos_glob", "pos_top_pos", "pos_taker_1h", "pos_oi_qv", "pos_doi_spike", "pos_taker_spike"):
        g = PA[PA[c].notna()]
        if len(g) < 200:
            continue
        q = pd.qcut(g[c], 5, labels=False, duplicates="drop")
        t = g.groupby(q).agg(lo=(c, "min"), hi=(c, "max"), n=("agent", "size"), ev=("agent", "mean"), big=("big50_7d", "mean"))
        by_y = g.groupby([q, "year"]).agent.mean().unstack()
        res["quintiles"][c] = t.assign(**{f"ev_{y}": by_y[y] for y in by_y.columns}).reset_index(drop=True).to_dict("records")
        print(f"  {c:<16}" + "  ".join(f"Q{i+1} {r.ev*100:+.2f}% ({by_y.iloc[i].get('2024-25', np.nan)*100:+.1f}/{by_y.iloc[i].get('2026', np.nan)*100:+.1f})" for i, r in enumerate(t.itertuples())))
    v = res["pooled|A+POS-strict"]["agent_vs_A"]
    yrs = all(res[f"{y}|A+POS-strict"]["agent_vs_A"][0] >= 0 for y in ("2024-25", "2026"))
    res["verdict"] = {"strict": "ADOPT" if v[1] > 0 and yrs else "KEEP A",
                      "near": "PASS (shadow next)" if res["pooled|A+POS-near"]["agent_vs_A"][1] > 0 and all(res[f"{y}|A+POS-near"]["agent_vs_A"][0] >= 0 for y in ("2024-25", "2026")) else "FAIL"}
    print(f"\nVERDICT  strict: {res['verdict']['strict']}   near (optimistic): {res['verdict']['near']}")
    (OUT_DIR / "positioning.json").write_text(json.dumps(res, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
