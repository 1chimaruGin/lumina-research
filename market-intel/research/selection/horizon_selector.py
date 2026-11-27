#!/usr/bin/env python3
"""
Select the pool for the agent's horizon (RESEARCH.md §4.14, pre-registered).

    python research/selection/horizon_selector.py            # paths cached in out/sel_*.parquet

The live scorer ranks spikes on the 24 h peak; the agent holds up to 7 days on a
15% trail. Three selectors, same inputs and monthly walk-forward as the scorer:
  A  q90 on log1p(24 h peak)            (today)
  C  q90 on log1p(7-day peak)            7-day label embargo
  B  mean regressor on TRAIL15 net       7-day label embargo
Pool = within-month pct >= 0.85 under each -> same trades per month. Each spike's
bracket / TRAIL15 / agent v1 outcome comes from its own minute path; agent v1's
cut uses ONE walk-forward P(stop) trained on all spikes, so pools are judged by
the same agent.
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import json
import warnings

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier, HistGradientBoostingRegressor

from live.agent_features import CHECKPOINTS, PATH, checkpoint_features, still_open
from live.common import MIN
from live.model import PARAMS, BIG_QUANTILE
from predict5 import FEATS
from vss import klines
from vss.config import OUT_DIR

warnings.filterwarnings("ignore")
ALL = FEATS + ["same_min", "same_5min"]
POST, DAYB, WEEK = 7*1440, 1440, 7*86_400_000
UP, DN, TR = 0.15, -0.15, 0.15
FEE, FUND = 0.0008, 0.0003
THETA, CUT_FROM, POOL = 0.25, 30, 0.85
WARM = 3
GBM_CLS = dict(max_depth=3, max_iter=300, learning_rate=0.04, min_samples_leaf=40, l2_regularization=1.0, random_state=0)
CACHE_S, CACHE_C = OUT_DIR / "sel_spikes.parquet", OUT_DIR / "sel_ckpt.parquet"


# ----------------------------------------------------------------- paths --
def one_spike(t, h, l, c, v, i):
    """Outcomes + checkpoint rows for the spike at bar i (None if no usable path)."""
    if i + 2 >= len(t) or t[i+1] != t[i] + MIN:
        return None
    ref = c[i]
    if not np.isfinite(ref) or ref <= 0:
        return None
    e_px = (h[i+1] + l[i+1])/2
    a, b = i + 2, min(i + 2 + POST, len(t))
    tt = t[a:b]
    if len(tt) < DAYB:
        return None
    gap = np.flatnonzero(np.diff(tt) != MIN)
    if len(gap):
        b = a + gap[0] + 1
        if b - a < DAYB:
            return None
    hi = h[a:b]/e_px - 1; lo = l[a:b]/e_px - 1; cl = c[a:b]/e_px - 1
    vol = v[a:b]/max(v[i], 1e-9)
    n = len(hi)
    # bracket +15/-15 inside 24 h
    h24, l24 = hi[:DAYB], lo[:DAYB]
    u = np.flatnonzero(h24 >= UP); d = np.flatnonzero(l24 <= DN)
    fu = u[0] if len(u) else None; fd = d[0] if len(d) else None
    if fd is not None and (fu is None or fd <= fu):
        brk = DN - FEE - FUND*(fd+1)/DAYB; y_stop = 1
    elif fu is not None:
        brk = UP - FEE - FUND*(fu+1)/DAYB; y_stop = 0
    else:
        brk = cl[DAYB-1] - FEE - FUND; y_stop = 0
    # TRAIL15 over the available path (<= 7 d)
    peak_prev = np.concatenate([[0.0], np.maximum.accumulate(hi)[:-1]])
    br = np.flatnonzero(lo <= peak_prev - TR)
    if len(br):
        jx = int(br[0]); trl_px = peak_prev[jx] - TR
    else:
        jx = n; trl_px = cl[-1]
    trl = trl_px - FEE - FUND*min(jx + 1, n)/DAYB
    out = {"entry_rel": e_px/ref - 1, "brk": brk, "trl": trl, "jx": jx, "n_bars": n, "full7": n == POST,
           "peak7": float(max(0.0, np.nanmax(hi))), "peak24e": float(max(0.0, np.nanmax(h24))),
           "big20_7d": bool(np.nanmax(hi) >= 0.20), "big50_7d": bool(np.nanmax(hi) >= 0.50), "y_stop": y_stop}
    rows = []
    for tc in CHECKPOINTS:
        if tc - 1 >= n or not still_open(hi, lo, tc, UP, DN):
            continue
        f = checkpoint_features(hi, lo, cl, vol, tc)
        if f is not None:
            rows.append({**f, "cl_t": float(cl[tc-1])})
    return out, rows


def build_all(R: pd.DataFrame):
    if CACHE_S.exists() and CACHE_C.exists():
        S, C = pd.read_parquet(CACHE_S), pd.read_parquet(CACHE_C)
        if len(S) and S.rid.max() < len(R):
            print(f"paths from cache: {len(S):,} spikes, {len(C):,} checkpoint rows"); return S, C
    S, C = [], []
    for k, (sym, g) in enumerate(R.groupby("symbol"), 1):
        d = klines.load("um", sym)
        if d is None or d.empty:
            continue
        t = d.ts.to_numpy(); h = d.high.to_numpy(float); l = d.low.to_numpy(float); c = d.close.to_numpy(float)
        v = (d.quote_volume if "quote_volume" in d else d.volume).to_numpy(float)
        for rid, ts in zip(g.index, g.ts):
            i = int(np.searchsorted(t, ts))
            if i >= len(t) or t[i] != ts:
                continue
            r = one_spike(t, h, l, c, v, i)
            if r is None:
                continue
            S.append({"rid": rid, **r[0]})
            C += [{"rid": rid, **x} for x in r[1]]
        if k % 50 == 0:
            print(f"  {k} symbols, {len(S):,} spikes", flush=True)
    S, C = pd.DataFrame(S), pd.DataFrame(C)
    S.to_parquet(CACHE_S); C.to_parquet(CACHE_C)
    print(f"paths: {len(S):,} spikes with a 24h+ path ({S.full7.mean()*100:.0f}% full 7 d), {len(C):,} checkpoint rows")
    return S, C


# ---------------------------------------------------------------- scores --
def walk_forward(R, target, embargo_ms, kind, months):
    s = pd.Series(np.nan, index=R.index)
    for j, M in enumerate(months):
        if j < WARM:
            continue
        m0 = pd.Timestamp(M + "-01", tz="UTC").value // 10**6
        tr = R[(R.ts + embargo_ms <= m0) & R[target].notna()]
        te = R.index[R.month == M]
        if len(tr) < 1000 or not len(te):
            continue
        if kind == "q90":
            m = HistGradientBoostingRegressor(loss="quantile", quantile=BIG_QUANTILE, **PARAMS)
        else:
            m = HistGradientBoostingRegressor(**PARAMS)
        m.fit(tr[ALL].astype(float), tr[target])
        s[te] = m.predict(R.loc[te, ALL].astype(float))
    return s


def boot_diff(a_day, b_day, n_=3000, seed=0):
    """per-day sums of pool B minus pool A over the union of days, per trade of A."""
    days = sorted(set(a_day.index) | set(b_day.index))
    A = a_day.reindex(days).fillna(0); B = b_day.reindex(days).fillna(0)
    rng = np.random.default_rng(seed); out = []
    sa, na, sb = A["sum"].to_numpy(), A["size"].to_numpy(), B["sum"].to_numpy()
    for _ in range(n_):
        k = rng.integers(0, len(days), len(days))
        out.append((sb[k].sum() - sa[k].sum())/max(na[k].sum(), 1))
    return float(np.mean(out)), float(np.percentile(out, 2.5)), float(np.percentile(out, 97.5))


def main() -> int:
    R = pd.read_parquet(OUT_DIR / "backfill_spikes.parquet")
    R = R[R[ALL].notna().mean(axis=1) > 0.5].sort_values("ts").reset_index(drop=True)
    S, C = build_all(R)
    R = R.join(S.set_index("rid"), how="inner")
    R["day"] = R.ts // 86_400_000
    R["y_A"] = np.log1p(R.max_gain.clip(lower=0))
    R["y_C"] = np.where(R.full7, np.log1p(R.peak7), np.nan)
    R["y_B"] = np.where(R.full7 | (R.jx < R.n_bars), R.trl.clip(-0.30, 1.0), np.nan)   # complete trail or a real exit
    months = sorted(R.month.unique())
    print(f"{len(R):,} spikes {months[0]}..{months[-1]}; scoring A / C / B walk-forward", flush=True)
    R["s_A"] = walk_forward(R, "y_A", 86_400_000, "q90", months)
    R["s_C"] = walk_forward(R, "y_C", WEEK, "q90", months)
    R["s_B"] = walk_forward(R, "y_B", WEEK, "mean", months)
    for k in "ACB":
        R[f"p_{k}"] = R.groupby("month")[f"s_{k}"].rank(pct=True)
    # ---- one P(stop) for all spikes, walk-forward (pct_period = A's within-month pct, as live)
    Ck = C.merge(R[["month", "ts", "p_A", "y_stop"] + FEATS], left_on="rid", right_index=True).rename(columns={"p_A": "pct_period"})
    X = PATH + FEATS + ["pct_period"]
    Ck["p"] = np.nan
    for j, M in enumerate(months):
        if j < WARM:
            continue
        m0 = pd.Timestamp(M + "-01", tz="UTC").value // 10**6
        tr = Ck[(Ck.ts + 86_400_000 <= m0) & Ck.pct_period.notna()]; te = Ck.index[Ck.month == M]   # warm-up months have no pct yet
        if len(tr) < 2000 or not len(te):
            continue
        Ck.loc[te, "p"] = HistGradientBoostingClassifier(**GBM_CLS).fit(tr[X].astype(float), tr.y_stop).predict_proba(Ck.loc[te, X].astype(float))[:, 1]
    first = Ck[(Ck.t >= CUT_FROM) & (Ck.p > THETA)].sort_values("t").groupby("rid", sort=False).head(1)
    first = first[first.t - 1 < R.loc[first.rid, "jx"].to_numpy()]
    R["agent"] = R.trl
    R.loc[first.rid, "agent"] = first.cl_t.to_numpy() - FEE - FUND*first.t.to_numpy()/DAYB
    R["cut"] = False; R.loc[first.rid, "cut"] = True
    ok = R[["p_A", "p_C", "p_B"]].notna().all(axis=1) & R.index.isin(Ck.loc[Ck.p.notna(), "rid"].unique())
    E = R[ok].copy(); E["year"] = np.where(E.month < "2026-01", "2024-25", "2026")
    print(f"evaluation set: {len(E):,} spikes, {E.month.min()}..{E.month.max()}")
    res = {}
    f = lambda b: f"{b[0]*100:+.2f}pp [{b[1]*100:+.2f},{b[2]*100:+.2f}]"
    for y in ("2024-25", "2026", "pooled"):
        G = E if y == "pooled" else E[E.year == y]
        pools = {k: G[G[f"p_{k}"] >= POOL] for k in "ACB"}
        print(f"\n=== {y} ===")
        print(f"  {'pool':<6}{'n':>6}{'agent':>9}{'TRAIL15':>9}{'bracket':>9}{'win':>6}{'+20%/7d':>9}{'+50%/7d':>9}{'worst5%':>9}{'overlap A':>11}   agent vs A")
        aday = pools["A"].groupby("day").agent.agg(["sum", "size"])
        for k, P in pools.items():
            b = boot_diff(aday, P.groupby("day").agent.agg(["sum", "size"])) if k != "A" else (0.0, 0.0, 0.0)
            bt = boot_diff(pools["A"].groupby("day").trl.agg(["sum", "size"]), P.groupby("day").trl.agg(["sum", "size"])) if k != "A" else (0.0, 0.0, 0.0)
            ov = len(set(P.index) & set(pools["A"].index))/max(len(P), 1)
            res[f"{y}|{k}"] = {"n": int(len(P)), "agent": float(P.agent.mean()), "trail": float(P.trl.mean()), "bracket": float(P.brk.mean()),
                               "win": float((P.agent > 0).mean()), "big20": float(P.big20_7d.mean()), "big50": float(P.big50_7d.mean()),
                               "worst5": float(P.agent.quantile(0.05)), "overlap_A": ov, "agent_vs_A": b, "trail_vs_A": bt}
            print(f"  {k:<6}{len(P):>6}{P.agent.mean()*100:>+8.2f}%{P.trl.mean()*100:>+8.2f}%{P.brk.mean()*100:>+8.2f}%{(P.agent>0).mean()*100:>5.0f}%"
                  f"{P.big20_7d.mean()*100:>8.0f}%{P.big50_7d.mean()*100:>8.1f}%{P.agent.quantile(.05)*100:>+8.2f}%{ov*100:>10.0f}%   {f(b) if k != 'A' else '—'}"
                  + (f"   (trail vs A {f(bt)})" if k != "A" else ""))
    verdict = {}
    for k in "CB":
        lb_pooled = res[f"pooled|{k}"]["agent_vs_A"][1]
        yrs = all(res[f"{y}|{k}"]["agent_vs_A"][0] >= 0 for y in ("2024-25", "2026"))
        verdict[k] = "ADOPT" if lb_pooled > 0 and yrs else "KEEP A"
    res["verdict"] = verdict
    print(f"\nVERDICT (adopt if pooled LB > 0 and both years >= 0):  C {verdict['C']}   B {verdict['B']}")
    (OUT_DIR / "horizon_selector.json").write_text(json.dumps(res, indent=1, default=float))
    E[["symbol", "ts", "month", "p_A", "p_C", "p_B", "agent", "trl", "brk", "peak7", "big20_7d", "big50_7d", "cut"]].to_parquet(OUT_DIR / "horizon_selector_rows.parquet")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
