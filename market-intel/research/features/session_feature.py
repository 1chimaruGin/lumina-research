#!/usr/bin/env python3
"""
Session-of-day as a scorer input, judged at equal trades on 24 months (RESEARCH.md §6 item 3).

    python research/features/session_feature.py        # writes out/session_feature.json

The timing pages show hour and weekday differences inside each band. The only
honest way to use that is INSIDE the scorer, so the ranking can trade a
mediocre 03:00 spike for a better 15:00 one at the same number of trades.
Two scorers are fitted walk-forward exactly like causal_pct.score (monthly q90
regressor, Binance 24 months): BASE = the 41 live inputs; TIME = BASE +
hour-of-day as sin/cos + weekend flag. Pools are within-month percentile
bands, so both variants take the SAME number of trades per month; the
comparison is the mean +15/-15 (and +10/-5) payoff of the pool, with a
day bootstrap of the per-day difference, by year and pooled.

Pre-registered kill: TIME - BASE pooled 24-month EV15 on the >=0.85 pool <= 0,
or its 95% day-bootstrap interval contains 0 -> the feature is not added.
A +0.95 band or top-1/day improvement alone does not count (narrow bands are
not trusted live).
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
from vss.config import OUT_DIR

warnings.filterwarnings("ignore")
BASE = FEATS + ["same_min", "same_5min"]
TIME = BASE + ["hr_sin", "hr_cos", "is_weekend"]
WARM = 3
FEE = 0.0008


def pay(res, up, dn, end):
    return np.select([res == "win", res == "stop"], [up - FEE, dn - FEE], end - FEE)


def walk_forward(R: pd.DataFrame, cols: list[str]) -> np.ndarray:
    s = np.full(len(R), np.nan)
    months = sorted(R.month.unique())
    for i, M in enumerate(months):
        if i < WARM:
            continue
        tr = (R.month < M).to_numpy(); te = (R.month == M).to_numpy()
        m = HistGradientBoostingRegressor(loss="quantile", quantile=BIG_QUANTILE, **PARAMS)
        m.fit(R.loc[tr, cols].astype(float), np.log1p(R.loc[tr, "peak24"]))
        s[te] = m.predict(R.loc[te, cols].astype(float))
        print(f"    {M}: {int(tr.sum()):,} -> {int(te.sum()):,}", flush=True)
    return s


def boot_diff(a: pd.DataFrame, b: pd.DataFrame, n_=2000):
    """per-day sums of payoff in pool A minus pool B, over days present in either; returns mean, lo, hi per trade."""
    da = a.groupby("day").pay15.agg(["sum", "size"]); db = b.groupby("day").pay15.agg(["sum", "size"])
    days = sorted(set(da.index) | set(db.index)); da = da.reindex(days).fillna(0); db = db.reindex(days).fillna(0)
    rng = np.random.default_rng(0); out = []
    for _ in range(n_):
        k = rng.choice(len(days), len(days), replace=True)
        out.append((da["sum"].to_numpy()[k].sum() - db["sum"].to_numpy()[k].sum()) / max(da["size"].to_numpy()[k].sum(), 1))
    return float(np.mean(out)), float(np.percentile(out, 2.5)), float(np.percentile(out, 97.5))


def main() -> int:
    R = pd.read_parquet(OUT_DIR / "backfill_spikes.parquet")
    R = R[R[BASE].notna().mean(axis=1) > 0.5].sort_values("ts").reset_index(drop=True)
    t = pd.to_datetime(R.ts, unit="ms", utc=True)
    R["month"] = t.dt.strftime("%Y-%m"); R["day"] = R.ts // 86_400_000
    R["peak24"] = R.max_gain.clip(lower=0)
    hr = t.dt.hour + t.dt.minute/60
    R["hr_sin"] = np.sin(2*np.pi*hr/24); R["hr_cos"] = np.cos(2*np.pi*hr/24); R["is_weekend"] = (t.dt.dayofweek >= 5).astype(float)
    R["pay15"] = pay(R.res15, 0.15, -0.15, R.end_ret); R["pay10"] = pay(R.res10, 0.10, -0.05, R.end_ret)
    R["year"] = np.where(R.month < "2026-01", "2024-25", "2026")
    res = {}
    for name, cols in (("BASE", BASE), ("TIME", TIME)):
        print(f"  {name}: walk-forward")
        R[f"s_{name}"] = walk_forward(R, cols)
        R[f"p_{name}"] = R.groupby("month")[f"s_{name}"].rank(pct=True)
    S = R[R.s_BASE.notna() & R.s_TIME.notna() & R.res15.notna()].copy()
    print(f"\n{len(S):,} scored spikes, {S.month.min()}..{S.month.max()}")
    print(f"  {'pool':<14}{'year':<9}{'n':>6}{'BASE EV15':>11}{'TIME EV15':>11}{'diff':>22}{'BASE EV10':>11}{'TIME EV10':>11}{'overlap':>9}")
    for pool, lo in (("pct>=0.85", 0.85), ("pct>=0.95", 0.95)):
        for y in ("2024-25", "2026", "pooled"):
            g = S if y == "pooled" else S[S.year == y]
            a = g[g.p_BASE >= lo]; b = g[g.p_TIME >= lo]
            m, l, h = boot_diff(b, a)
            ov = len(set(a.index) & set(b.index)) / max(len(a), 1)
            res[f"{pool}|{y}"] = {"n_base": len(a), "n_time": len(b), "ev15_base": float(a.pay15.mean()), "ev15_time": float(b.pay15.mean()),
                                  "diff_pp": m, "lo": l, "hi": h, "ev10_base": float(a.pay10.mean()), "ev10_time": float(b.pay10.mean()), "overlap": ov}
            print(f"  {pool:<14}{y:<9}{len(a):>6}{a.pay15.mean()*100:>+10.2f}%{b.pay15.mean()*100:>+10.2f}%{m*100:>+9.2f}pp [{l*100:+.2f},{h*100:+.2f}]{a.pay10.mean()*100:>+10.2f}%{b.pay10.mean()*100:>+10.2f}%{ov*100:>8.0f}%")
    # top-1 per day (equal trades by construction)
    for y in ("2024-25", "2026", "pooled"):
        g = S if y == "pooled" else S[S.year == y]
        a = g.sort_values("s_BASE", ascending=False).groupby("day", sort=False).head(1); b = g.sort_values("s_TIME", ascending=False).groupby("day", sort=False).head(1)
        m, l, h = boot_diff(b, a)
        print(f"  {'top1/day':<14}{y:<9}{len(a):>6}{a.pay15.mean()*100:>+10.2f}%{b.pay15.mean()*100:>+10.2f}%{m*100:>+9.2f}pp [{l*100:+.2f},{h*100:+.2f}]")
        res[f"top1|{y}"] = {"n": len(a), "ev15_base": float(a.pay15.mean()), "ev15_time": float(b.pay15.mean()), "diff_pp": m, "lo": l, "hi": h}
    k = res["pct>=0.85|pooled"]; verdict = "ADD" if k["diff_pp"] > 0 and k["lo"] > 0 else "DO NOT ADD"
    res["verdict"] = verdict
    print(f"\nVERDICT {verdict}: pct>=0.85 pooled TIME-BASE {k['diff_pp']*100:+.2f}pp [{k['lo']*100:+.2f},{k['hi']*100:+.2f}]")
    (OUT_DIR / "session_feature.json").write_text(json.dumps(res, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
