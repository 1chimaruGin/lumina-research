#!/usr/bin/env python3
"""
Agent knobs, offline on the 24-month Binance pool (RESEARCH.md §6 item 4).

    python research/agent/knobs.py          # writes out/agent_knobs.json

Knobs: trail width 10 / 15 / 20 (with and without the cut), theta chosen per
band (0.85-0.94 vs 0.95+) on the previous month instead of one theta, and a
partial profit (sell half at +20%, trail the rest). All on the same arrays as
agent_policy.py: entry = mid of the bar after the spike, 0.08% fee + 0.03%/day
funding, P(stop) walk-forward by month (cached in out/agent_pstop_wf.parquet).

Reference arm = AGENT v1 as the live shadow runs it: TRAIL15 + cut at
P(stop) > 0.25 from the 30-minute checkpoint. Every knob is reported against
BRACKET and against AGENT v1 with a day bootstrap, per year and pooled.

Pre-registered adoption rule: a knob replaces the shadow's setting only if it
beats AGENT v1 with the day-bootstrap lower bound > 0 in BOTH 2024-25 and 2026.
(The second-market test found the trail base itself does not replicate off
Binance, so this is a high bar by design.)
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import json
import warnings

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier

from live.agent_features import CHECKPOINTS, checkpoint_features
from predict5 import FEATS
from vss.config import OUT_DIR

warnings.filterwarnings("ignore")
FEE, FUND, DAYB = 0.0008, 0.0003, 1440
UP, DN = 0.15, -0.15
THS = (0.2, 0.25, 0.3, 0.35, 0.4, 0.5)
GBM = dict(max_depth=3, max_iter=300, learning_rate=0.04, min_samples_leaf=40, l2_regularization=1.0, random_state=0)
PATH = ["ret_now", "max_sf", "min_sf", "dd_peak", "min_since_peak", "p_r5", "p_r15", "above_share", "rng_sf", "vol5", "vol15", "t"]
X_COLS = PATH + FEATS + ["pct_period"]
CUT_FROM, THETA0 = 30, 0.25


def load():
    z = np.load(OUT_DIR / "agent_paths.npz"); H, L, C, V, pre = z["H"], z["L"], z["C"], z["V"], int(z["pre"])
    P = pd.read_parquet(OUT_DIR / "agent_pool.parquet")
    k0 = pre + 2; pe = P.entry_rel.to_numpy()
    hi = (1 + H[:, k0:])/(1 + pe[:, None]) - 1; lo = (1 + L[:, k0:])/(1 + pe[:, None]) - 1
    cl = (1 + C[:, k0:])/(1 + pe[:, None]) - 1; vol = V[:, k0:]
    return P, hi, lo, cl, vol


def bracket(hi, lo, cl):
    n = len(hi); net = np.full(n, np.nan); stop_at = np.full(n, np.nan); win_at = np.full(n, np.nan)
    for i in range(n):
        h24, l24 = hi[i, :DAYB], lo[i, :DAYB]
        if np.isnan(h24).sum() > 40:
            continue
        u = np.flatnonzero(h24 >= UP); d = np.flatnonzero(l24 <= DN)
        fu = u[0] if len(u) else None; fd = d[0] if len(d) else None
        win_at[i] = fu if fu is not None else np.nan; stop_at[i] = fd if fd is not None else np.nan
        if fd is not None and (fu is None or fd <= fu):
            net[i] = DN - FEE - FUND*(fd+1)/DAYB
        elif fu is not None:
            net[i] = UP - FEE - FUND*(fu+1)/DAYB
        else:
            last = np.flatnonzero(~np.isnan(cl[i, :DAYB]))[-1]; net[i] = cl[i, last] - FEE - FUND*(last+1)/DAYB
    return net, stop_at, win_at


def trail(hi, lo, cl, w):
    """net return, exit bar index j (len if never broke) under a w-wide trail from the running peak (seeded 0)."""
    n = len(hi); net = np.full(n, np.nan); jx = np.full(n, -1)
    for i in range(n):
        hh = hi[i]; ok = ~np.isnan(hh); hh, ll, cc = hh[ok], lo[i][ok], cl[i][ok]
        if len(hh) < DAYB - 40:
            continue
        peak_prev = np.concatenate([[0.0], np.maximum.accumulate(hh)[:-1]])
        br = np.flatnonzero(ll <= peak_prev - w)
        if len(br):
            j = br[0]; net[i] = peak_prev[j] - w - FEE - FUND*(j+1)/DAYB; jx[i] = j
        else:
            net[i] = cc[-1] - FEE - FUND*len(hh)/DAYB; jx[i] = len(hh)
    return net, jx


def partial(hi, lo, cl, w, tp=0.20, frac=0.5):
    """sell `frac` at the first touch of +tp (if before the trail breaks), trail the rest with width w."""
    tnet, jx = trail(hi, lo, cl, w); n = len(hi); net = tnet.copy(); t_tp = np.full(n, -1)
    for i in range(n):
        if np.isnan(tnet[i]):
            continue
        u = np.flatnonzero(hi[i] >= tp)
        if len(u) and u[0] < jx[i]:                      # same bar as the trail break -> trail first (conservative)
            t_tp[i] = u[0]
            net[i] = frac*(tp - FEE - FUND*(u[0]+1)/DAYB) + (1 - frac)*tnet[i]
    return net, jx, t_tp


def pstop_rows(P, hi, lo, cl, vol, stop_at, win_at):
    cache = OUT_DIR / "agent_pstop_wf.parquet"
    if cache.exists():
        R = pd.read_parquet(cache)
        if len(R) and R.i.max() < len(P):
            print(f"  P(stop) walk-forward from cache ({len(R):,} rows)"); return R
    rows = []
    for tt in CHECKPOINTS:
        open_ = ~((stop_at < tt) | (win_at < tt))
        for i in np.flatnonzero(open_):
            if np.isnan(cl[i, tt-1]):
                continue
            f = checkpoint_features(hi[i], lo[i], cl[i], vol[i], tt)
            if f is None:
                continue
            rows.append({"i": i, "t": tt, **f, "y_stop": int(not np.isnan(stop_at[i]) and (np.isnan(win_at[i]) or stop_at[i] <= win_at[i]))})
    R = pd.DataFrame(rows).merge(P[["month", "pct_period"] + FEATS].reset_index().rename(columns={"index": "i"}), on="i")
    R["p"] = np.nan
    months = sorted(R.month.unique())
    for M in months[3:]:
        tr = R[R.month < M]; te = R.index[R.month == M]
        if len(tr) < 300 or not len(te):
            continue
        m = HistGradientBoostingClassifier(**GBM).fit(tr[X_COLS].astype(float), tr.y_stop)
        R.loc[te, "p"] = m.predict_proba(R.loc[te, X_COLS].astype(float))[:, 1]
        print(f"    P(stop) {M}: {len(tr):,} -> {len(te):,}", flush=True)
    R = R[R.p.notna()].reset_index(drop=True); R.to_parquet(cache); return R


def apply_cut(base_net, jx, cl, Rp, theta, t_tp=None, frac=0.5, tp=0.20, cut_from=CUT_FROM):
    """exit the (remaining) position at the first checkpoint >= cut_from with p > theta, if nothing resolved it before."""
    net = base_net.copy(); cut = np.zeros(len(net), bool)
    th = theta if np.ndim(theta) else np.full(len(net), float(theta))
    first = Rp[Rp.t >= cut_from].sort_values("t")
    first = first[first.p > th[first.i.to_numpy()]].groupby("i", sort=False).head(1)
    for i, tt in zip(first.i.to_numpy().astype(int), first.t.to_numpy().astype(int)):
        if np.isnan(net[i]) or jx[i] <= tt - 1:          # trail already out
            continue
        px = cl[i, tt-1] - FEE - FUND*tt/DAYB
        if t_tp is not None and 0 <= t_tp[i] < tt - 1:   # half already sold at +tp
            net[i] = frac*(tp - FEE - FUND*(t_tp[i]+1)/DAYB) + (1 - frac)*px
        else:
            net[i] = px
        cut[i] = True
    return net, cut


def boot(diff, day, n_=1500):
    rng = np.random.default_rng(0); d = pd.Series(diff).groupby(day).agg(["sum", "size"]); out = []
    for _ in range(n_):
        s = d.loc[rng.choice(d.index, len(d), replace=True)]; out.append(s["sum"].sum()/s["size"].sum())
    return float(np.mean(out)), float(np.percentile(out, 2.5)), float(np.percentile(out, 97.5))


def main() -> int:
    P, hi, lo, cl, vol = load()
    P["year"] = np.where(P.month < "2026-01", "2024-25", "2026"); P["day"] = P.ts // 86_400_000
    brk, stop_at, win_at = bracket(hi, lo, cl)
    Rp = pstop_rows(P, hi, lo, cl, vol, stop_at, win_at)
    scored = np.isin(np.arange(len(P)), Rp.i.unique()) & ~np.isnan(brk)
    print(f"{int(scored.sum()):,} pool spikes with a path and a walk-forward P(stop)")
    arms = {"BRACKET": (brk, np.zeros(len(P), bool))}
    trails = {w: trail(hi, lo, cl, w) for w in (0.10, 0.15, 0.20)}
    for w, (tn, jx) in trails.items():
        arms[f"TRAIL{int(w*100)}"] = (tn, np.zeros(len(P), bool))
        arms[f"TRAIL{int(w*100)}+CUT.25"] = apply_cut(tn, jx, cl, Rp, THETA0)
    arms["AGENT v1"] = arms["TRAIL15+CUT.25"]
    for w in (0.15, 0.20):
        pn, jx, t_tp = partial(hi, lo, cl, w)
        arms[f"PART50@20 TRAIL{int(w*100)}"] = (pn, np.zeros(len(P), bool))
        arms[f"PART50@20 TRAIL{int(w*100)}+CUT.25"] = apply_cut(pn, jx, cl, Rp, THETA0, t_tp=t_tp)
    # theta by band, chosen on month M-1 (and a single theta chosen the same way, for a fair comparison)
    tn, jx = trails[0.15]; months = sorted(P.month[scored].unique())
    band = np.where(P.pct_period >= 0.95, "hi", "lo")
    th_band = np.full(len(P), np.nan); th_one = np.full(len(P), np.nan)
    for j, M in enumerate(months[1:], 1):
        prev = (P.month == months[j-1]).to_numpy() & scored; cur = (P.month == M).to_numpy()
        if prev.sum() < 20:
            continue
        cand = {th: apply_cut(tn, jx, cl, Rp, th)[0] for th in THS}
        best1 = max(THS, key=lambda th: np.nanmean(cand[th][prev])); th_one[cur] = best1
        for b in ("lo", "hi"):
            pb = prev & (band == b)
            bestb = max(THS, key=lambda th: np.nanmean(cand[th][pb])) if pb.sum() >= 10 else best1
            th_band[cur & (band == b)] = bestb
    sel = ~np.isnan(th_band)
    arms["TRAIL15+CUT(th M-1)"] = apply_cut(tn, jx, cl, Rp, np.where(sel, th_one, 9.0))
    arms["TRAIL15+CUT(th by band M-1)"] = apply_cut(tn, jx, cl, Rp, np.where(sel, th_band, 9.0))
    ref = arms["AGENT v1"][0]; day = P.day.to_numpy(); out = {}
    for y in ("2024-25", "2026", "pooled"):
        m = scored & ((P.year == y).to_numpy() if y != "pooled" else True)
        print(f"\n=== {y}: {int(m.sum()):,} spikes ===")
        print(f"  {'arm':<30}{'EV':>8}{'win':>6}{'cut':>6}{'vs BRACKET':>26}{'vs AGENT v1':>26}")
        for name, (net, cut) in arms.items():
            mm = m & ~np.isnan(net)
            if name.endswith("M-1)"):
                mm = mm & sel
            vb = boot((net - brk)[mm], day[mm]); va = boot((net - ref)[mm], day[mm])
            out[f"{name}|{y}"] = {"n": int(mm.sum()), "ev": float(np.mean(net[mm])), "win": float(np.mean(net[mm] > 0)), "cut": float(np.mean(cut[mm])), "vs_bracket": vb, "vs_agent": va}
            f = lambda b: f"{b[0]*100:+.2f}pp [{b[1]*100:+.2f},{b[2]*100:+.2f}]"
            print(f"  {name:<30}{np.mean(net[mm])*100:>+7.2f}%{np.mean(net[mm]>0)*100:>5.0f}%{np.mean(cut[mm])*100:>5.0f}%{f(vb):>26}{f(va):>26}")
    winners = [a for a in arms if a != "AGENT v1" and all(out[f"{a}|{y}"]["vs_agent"][1] > 0 for y in ("2024-25", "2026"))]
    print(f"\nADOPTION RULE (beats AGENT v1, lower bound > 0 in both years): {winners or 'none'}")
    out["winners"] = winners
    (OUT_DIR / "agent_knobs.json").write_text(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
