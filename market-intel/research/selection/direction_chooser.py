#!/usr/bin/env python3
"""
§4.19 Direction chooser -- long, short or skip per spike, judged walk-forward.

    python research/selection/direction_chooser.py            # development verdict only
    python research/selection/direction_chooser.py --holdout  # + Oct 1 -> Nov 11 2026 (after the verdict is written)

Spikes: out/backfill_spikes.parquet (to 2026-09-18) + out/backfill_spikes_octnov.parquet (same code,
2026-09-19 on). Score = the size model walk-forward exactly as causal_pct.score. Pool A = within-month
pct >= 0.85.

Races are recomputed from the minute bars for BOTH sides: entry = mid of the bar after the spike, window
= the next 1440 bars, +-15% first touch, a bar touching both levels is the held side's loss, timeout exits
at the last close. Fee 0.08% round trip; funding not charged.

Chooser: HistGradientBoostingClassifier (scorer params), 3 classes from the long race (up / down /
timeout), inputs = the scorer's 41 features + score pct; for month M trained on rows with ts <= M - 24 h.
Arms: L (always long), S (always short), C (side = argmax of P(up), P(down)) on pool A; C-skip and C-all
are secondary. Kill criteria: RESEARCH.md §4.19.
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1] / "data"))

import argparse
import json
import sqlite3
import warnings

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier

from causal_pct import ALL, score as wf_score
from live.common import DB_PATH, MIN
from live.model import PARAMS
from vss import klines
from vss.config import OUT_DIR

warnings.filterwarnings("ignore")
FEE, TP, SL, WIN = 0.0008, 0.15, 0.15, 1440
DAY = 86_400_000
SPLIT = "2026-09-18 23:59"                    # older file up to here, octnov file after
DEV_END = pd.Timestamp("2026-10-01", tz="UTC")
HOLD_END = pd.Timestamp("2026-11-11", tz="UTC")
POOL = 0.85
INPUTS = ALL + ["pct_m"]


def load_spikes() -> pd.DataFrame:
    a = pd.read_parquet(OUT_DIR / "backfill_spikes.parquet")
    b = pd.read_parquet(OUT_DIR / "backfill_spikes_octnov.parquet")
    cut = int(pd.Timestamp(SPLIT, tz="UTC").timestamp()*1000)
    R = pd.concat([a[a.ts <= cut], b[b.ts > cut]], ignore_index=True)
    R = R.drop_duplicates(["symbol", "ts"]).sort_values("ts").reset_index(drop=True)
    R["month"] = pd.to_datetime(R.ts, unit="ms", utc=True).dt.strftime("%Y-%m")
    return R


def races(R: pd.DataFrame) -> pd.DataFrame:
    """Long and short +-15% first-touch results from the minute bars, per-side conservative ties."""
    out = {k: np.full(len(R), np.nan) for k in ("ent", "long", "short", "lres", "sres")}
    for sym, g in R.groupby("symbol"):
        d = klines.load("um", sym)
        if d is None or d.empty:
            continue
        t = d.ts.to_numpy(); h = d.high.to_numpy(float); l = d.low.to_numpy(float); c = d.close.to_numpy(float)
        for idx, ts in zip(g.index, g.ts):
            i = int(np.searchsorted(t, ts))
            if i + 1 + WIN >= len(t) or t[i] != ts or t[i+1] != ts + MIN:
                continue
            j0, j1 = i + 2, i + 2 + WIN
            if t[j1-1] - t[j0] != (WIN-1)*MIN:                  # need a contiguous 24 h window
                continue
            e = (h[i+1] + l[i+1])/2
            hh, ll = h[j0:j1]/e - 1, l[j0:j1]/e - 1
            up, dn = hh >= TP, ll <= -SL
            fu = int(np.argmax(up)) if up.any() else WIN
            fd = int(np.argmax(dn)) if dn.any() else WIN
            end = c[j1-1]/e - 1
            # long: target is up, stop is down; a bar with both = stop
            if fd <= fu and fd < WIN: lr, lp = 2, -SL
            elif fu < WIN: lr, lp = 0, TP
            else: lr, lp = 1, end
            # short: target is down, stop is up; a bar with both = stop
            if fu <= fd and fu < WIN: sr, sp = 2, -SL
            elif fd < WIN: sr, sp = 0, SL
            else: sr, sp = 1, -end
            out["ent"][idx] = e; out["long"][idx] = lp - FEE; out["short"][idx] = sp - FEE
            out["lres"][idx] = lr; out["sres"][idx] = sr
    for k, v in out.items():
        R[k] = v
    return R


def chooser(R: pd.DataFrame) -> pd.DataFrame:
    """P(up first), P(down first) for every scored spike, walk-forward by month with a 24 h embargo."""
    # class from the long race, but ties must not leak a side: a bar touching both levels is "down" for
    # the long book and "up" for the short book, so the label uses the first-touch order with ties = timeout
    lab = np.select([(R.lres == 0) & (R.sres == 2), (R.sres == 0) & (R.lres == 2)], [0, 2], 1)
    R["y"] = np.where(R.lres.notna(), lab, np.nan)
    R["pu"] = np.nan; R["pd"] = np.nan
    months = sorted(R.month[R.score.notna()].unique())
    for M in months:
        m0 = int(pd.Timestamp(M + "-01", tz="UTC").timestamp()*1000)
        tr = (R.ts <= m0 - DAY) & R.y.notna() & R.pct_m.notna()
        te = (R.month == M) & R.pct_m.notna()
        if tr.sum() < 2000 or not te.any():
            continue
        m = HistGradientBoostingClassifier(**PARAMS)
        m.fit(R.loc[tr, INPUTS].astype(float), R.loc[tr, "y"].astype(int))
        P = m.predict_proba(R.loc[te, INPUTS].astype(float))
        cls = list(m.classes_)
        R.loc[te, "pu"] = P[:, cls.index(0)]; R.loc[te, "pd"] = P[:, cls.index(2)]
    return R


def boot(x: np.ndarray, day: np.ndarray, n=2000, seed=0) -> tuple[float, float]:
    """95% day-block bootstrap interval of the mean."""
    rng = np.random.default_rng(seed)
    days = np.unique(day); idx = {d: np.flatnonzero(day == d) for d in days}
    ms = []
    for _ in range(n):
        pick = rng.choice(days, len(days))
        ms.append(np.concatenate([x[idx[d]] for d in pick]).mean())
    return tuple(np.percentile(ms, [2.5, 97.5]))


def report(S: pd.DataFrame, label: str) -> dict:
    S = S.copy()
    S["C"] = np.where(S.pu >= S.pd, S.long, S.short)
    S["day"] = S.ts // DAY
    S["year"] = S.month.str[:4]
    res = {"label": label, "n": int(len(S)), "days": int(S.day.nunique())}
    print(f"\n=== {label}: pool A, {len(S):,} trades over {S.day.nunique()} days ===")
    for arm in ("long", "short", "C"):
        lo, hi = boot(S[arm].to_numpy(), S.day.to_numpy())
        res[arm] = {"ev": float(S[arm].mean()), "lo": float(lo), "hi": float(hi)}
        print(f"  {arm:>5}  EV {S[arm].mean()*100:+.2f}%  [{lo*100:+.2f}, {hi*100:+.2f}]")
    d = (S.C - S.long).to_numpy(); lo, hi = boot(d, S.day.to_numpy())
    res["C_minus_L"] = {"pp": float(d.mean()), "lo": float(lo), "hi": float(hi)}
    print(f"  C - L  {d.mean()*100:+.2f}pp [{lo*100:+.2f}, {hi*100:+.2f}]   C chose short {(S.pu < S.pd).mean()*100:.0f}% of trades")
    m = S.groupby("month").agg(n=("C", "size"), L=("long", "mean"), S_=("short", "mean"), C=("C", "mean"),
                               short_share=("pu", lambda s: float((s < S.loc[s.index, "pd"]).mean())),
                               stopL=("lres", lambda s: float((s == 2).mean())))
    print("  month     n      L       S       C   C short%  long stop%")
    for M, r in m.iterrows():
        print(f"  {M}  {int(r.n):>4}  {r.L*100:+6.2f}  {r.S_*100:+6.2f}  {r.C*100:+6.2f}   {r.short_share*100:5.0f}%   {r.stopL*100:5.0f}%")
    res["months_pos"] = int((m.C > 0).sum()); res["months"] = int(len(m))
    res["years"] = {y: float(g.C.mean()) for y, g in S.groupby("year")}
    print(f"  months C>0: {res['months_pos']}/{res['months']}   by year: " +
          "  ".join(f"{y} {v*100:+.2f}%" for y, v in res["years"].items()))
    return res


def secondary(S: pd.DataFrame, A: pd.DataFrame, label: str) -> None:
    S = S.copy(); A = A.copy()
    for X in (S, A):
        X["C"] = np.where(X.pu >= X.pd, X.long, X.short); X["conf"] = (X.pu - X.pd).abs()
    half = S[S.conf >= S.groupby("month").conf.transform("median")]
    top = A[A.conf >= A.groupby("month").conf.transform(lambda s: s.quantile(1 - (1 - POOL)))]
    print(f"  [{label} secondary] C-skip (confident half of pool A) EV {half.C.mean()*100:+.2f}% n={len(half)}   "
          f"C-all (top 15%/month by confidence, all spikes) EV {top.C.mean()*100:+.2f}% n={len(top)}")


def diagnostics(R: pd.DataFrame) -> None:
    """Offline Oct-Nov stop rate by band vs history, and live score_big parity on the same spikes."""
    print("\n=== diagnostics ===")
    t = pd.to_datetime(R.ts, unit="ms", utc=True)
    G = R[R.lres.notna() & R.pct_m.notna()].copy()
    G["period"] = np.where(t[G.index] >= DEV_END, "Oct-Nov 2026", "history")
    G["band"] = pd.cut(G.pct_m, [0, 0.85, 0.90, 0.95, 1.01], labels=["<0.85", "0.85-0.89", "0.90-0.94", "0.95+"], right=False)
    tab = G.groupby(["period", "band"], observed=True).agg(n=("long", "size"), stop=("lres", lambda s: (s == 2).mean()),
                                                           win=("lres", lambda s: (s == 0).mean()), L=("long", "mean"))
    print("  long race by band (offline):\n" + tab.assign(stop=tab.stop*100, win=tab.win*100, L=tab.L*100).round(1).to_string())
    c = sqlite3.connect(DB_PATH)
    live = pd.read_sql("select symbol, ts, score_big, pct_live from spikes where venue='binance' and score_big is not null", c)
    P = G[G.period == "Oct-Nov 2026"].merge(live, on=["symbol", "ts"], how="left")
    print(f"  Oct-Nov offline spikes {len(P)}, found in the live DB {P.score_big.notna().sum()}")
    Q = P[P.score_big.notna()]
    if len(Q) > 30:
        print(f"  spearman(offline score, live score_big) {Q.score.corr(Q.score_big, method='spearman'):.3f}   "
              f"top-15% overlap {((Q.pct_m >= POOL) & (Q.score_big.rank(pct=True) >= POOL)).sum() / max((Q.pct_m >= POOL).sum(), 1)*100:.0f}%")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--holdout", action="store_true")
    a = ap.parse_args()
    cache = OUT_DIR / "direction_rows.parquet"
    if cache.exists():
        R = pd.read_parquet(cache)
    else:
        R = load_spikes()
        print(f"{len(R):,} spikes {R.month.min()} -> {R.month.max()}; scoring walk-forward ...", flush=True)
        R = wf_score(R)
        R = races(R)
        R["pct_m"] = R.groupby("month").score.rank(pct=True).where(R.score.notna())
        R = chooser(R)
        R.to_parquet(cache, index=False)
    ok = R.lres.notna() & R.pu.notna()
    agree = ((R.lres == 0) == (R.res15 == "win")) & ((R.lres == 2) == (R.res15 == "stop"))
    print(f"race check vs stored res15 (long side): agree {agree[ok & R.res15.notna()].mean()*100:.1f}% of {int((ok & R.res15.notna()).sum()):,}")
    t = pd.to_datetime(R.ts, unit="ms", utc=True)
    pool = ok & (R.pct_m >= POOL)
    dev = R[pool & (t < DEV_END)]
    out = {"dev": report(dev, "DEVELOPMENT 2024-11 -> 2026-09")}
    secondary(dev, R[ok & (t < DEV_END)], "dev")
    if a.holdout:
        hold = R[pool & (t >= DEV_END) & (t < HOLD_END)]
        out["holdout"] = report(hold, "HOLDOUT 2026-10-01 -> 2026-11-11")
        secondary(hold, R[ok & (t >= DEV_END) & (t < HOLD_END)], "holdout")
        diagnostics(R)
    (OUT_DIR / "direction_chooser.json").write_text(json.dumps(out, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
