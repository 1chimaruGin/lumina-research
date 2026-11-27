#!/usr/bin/env python3
"""
Two agent actions built on the dump model (RESEARCH.md §4.13, pre-registered):

  FLIP(θs)     high P(stop) at a checkpoint -> close the long AND open a short
  PYRAMID(θp)  up >= +5% with low P(stop)  -> add a second unit, trail both

    python research/agent/flip_pyramid.py        # writes out/flip_pyramid.json

Binance: 24-month pool, walk-forward P(stop) (cache out/agent_pstop_wf.parquet).
Venues: bybit/okx/aster pools (Jul-Oct 2026), saved live model agent_pstop.joblib.
Everything per unit of capital; day bootstraps vs AGENT v1 (15% trail + cut 0.25 from 30).
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))

import json
import warnings

import joblib
import numpy as np
import pandas as pd

import knobs
from live.agent_features import CHECKPOINTS, checkpoint_features, still_open
from research.agent.build_paths import build
from research.venues.second_market import score_with_binance, POOL_PCT
from vss.config import OUT_DIR

warnings.filterwarnings("ignore")
FEE, FUND, DAYB = knobs.FEE, knobs.FUND, knobs.DAYB
UP, DN, TR = 0.15, -0.15, 0.15
THETA, CUT_FROM = 0.25, 30
FLIP_TH = (0.40, 0.50, 0.60)
PYR_TH = (0.05, 0.10)
PYR_T = (30, 60, 120, 240)


def agent_exit(hi, lo, cl, Rp, theta=THETA):
    """agent v1 per spike: (exit price rel. entry, exit bar index, cut flag); NaN if no path."""
    tn, jx = knobs.trail(hi, lo, cl, TR)
    n = len(hi); px = np.full(n, np.nan); bar = np.full(n, -1)
    for i in range(n):
        if np.isnan(tn[i]):
            continue
        hh = hi[i]; ok = ~np.isnan(hh); hh = hh[ok]; cc = cl[i][ok]
        if jx[i] < len(hh):
            peak_prev = max(0.0, hh[:jx[i]].max()) if jx[i] > 0 else 0.0
            px[i], bar[i] = peak_prev - TR, jx[i]
        else:
            px[i], bar[i] = cc[-1], len(hh) - 1
    cut = np.zeros(n, bool)
    first = Rp[(Rp.t >= CUT_FROM) & (Rp.p > theta)].sort_values("t").groupby("i", sort=False).head(1)
    for i, tt in zip(first.i.to_numpy().astype(int), first.t.to_numpy().astype(int)):
        if bar[i] < 0 or bar[i] <= tt - 1:
            continue
        px[i], bar[i], cut[i] = cl[i, tt-1], tt - 1, True
    return px, bar, cut


def net_long(entry_rel, exit_rel, bars_held):
    return (1 + exit_rel)/(1 + entry_rel) - 1 - FEE - FUND*bars_held/DAYB


def short_leg(hi, lo, cl, k, rule):
    """short opened at close of bar k (entry-rel prices); returns net return of the short unit."""
    base = 1 + cl[k]
    h = (1 + hi[k+1:k+1+DAYB])/base - 1; l = (1 + lo[k+1:k+1+DAYB])/base - 1; c = (1 + cl[k+1:k+1+DAYB])/base - 1
    ok = ~np.isnan(c)
    if ok.sum() < 60:
        return np.nan
    h, l, c = h[ok], l[ok], c[ok]
    if rule == "bracket":
        w = np.flatnonzero(l <= -0.15); s = np.flatnonzero(h >= 0.15)
        fw = w[0] if len(w) else None; fs = s[0] if len(s) else None
        if fs is not None and (fw is None or fs <= fw):
            return -0.15 - FEE - FUND*(fs+1)/DAYB
        if fw is not None:
            return 0.15 - FEE - FUND*(fw+1)/DAYB
        return -c[-1] - FEE - FUND*len(c)/DAYB
    # trail 15% from the running low (seeded at the flip price)
    low_prev = np.concatenate([[0.0], np.minimum.accumulate(l)[:-1]])
    br = np.flatnonzero(h >= low_prev + TR)
    if len(br):
        j = br[0]; return -(low_prev[j] + TR) - FEE - FUND*(j+1)/DAYB
    return -c[-1] - FEE - FUND*len(c)/DAYB


def arms(P, hi, lo, cl, Rp):
    """per-spike arrays: agent v1 net (1 unit), flip variants (long + short leg), pyramid variants (per-unit)."""
    n = len(P); px, bar, cut = agent_exit(hi, lo, cl, Rp)
    valid = bar >= 0
    agent = np.where(valid, net_long(0.0, px, bar + 1), np.nan)
    out = {"AGENT v1": (agent, np.zeros(n, bool))}
    first_any = Rp[Rp.t >= CUT_FROM].sort_values("t")
    for th in FLIP_TH:
        f = first_any[first_any.p > th].groupby("i", sort=False).head(1)
        for rule in ("bracket", "trail"):
            tot = agent.copy(); leg = np.full(n, np.nan); flag = np.zeros(n, bool)
            for i, tt in zip(f.i.to_numpy().astype(int), f.t.to_numpy().astype(int)):
                k = tt - 1
                if not valid[i] or bar[i] < k:                      # long already out before this checkpoint
                    continue
                if not still_open(hi[i], lo[i], tt, UP, DN):
                    pass                                            # the long may be past the bracket; the flip still applies to the agent's position
                s = short_leg(hi[i], lo[i], cl[i], k, rule)
                if np.isnan(s):
                    continue
                long_net = net_long(0.0, cl[i, k], tt)              # close the long here (as a cut at this θ would)
                leg[i] = s; flag[i] = True
                tot[i] = long_net + s                                # same unit reused: 1 unit long, then 1 unit short
            out[f"FLIP>{th} {rule}"] = (tot, flag)
            out[f"  short leg >{th} {rule}"] = (leg, flag)
    pyr_rows = Rp[Rp.t.isin(PYR_T)].sort_values("t")
    for th in PYR_TH:
        per_unit = agent.copy(); units = np.ones(n); flag = np.zeros(n, bool); pnl2 = np.zeros(n)
        cand = pyr_rows[(pyr_rows.p < th) & (pyr_rows.ret_now >= 0.05)].groupby("i", sort=False).head(1)
        for i, tt in zip(cand.i.to_numpy().astype(int), cand.t.to_numpy().astype(int)):
            k = tt - 1
            if not valid[i] or bar[i] <= k:
                continue
            add = net_long(cl[i, k], px[i], bar[i] - k)
            units[i] = 2; flag[i] = True; pnl2[i] = agent[i] + add
            per_unit[i] = pnl2[i]/2
        out[f"PYRAMID<{th} per-unit"] = (per_unit, flag)
        out[f"  PYRAMID<{th} per-trade (2u)"] = (np.where(flag, pnl2, agent), flag)
    return out, valid


def report(name, P, out, valid, ref_key="AGENT v1"):
    day = (P.ts // 86_400_000).to_numpy(); ref = out[ref_key][0]; res = {}
    years = [("2024-25", P.month < "2026-01"), ("2026", P.month >= "2026-01"), ("pooled", pd.Series(True, index=P.index))] if "month" in P else [("pooled", pd.Series(True, index=P.index))]
    for y, m in years:
        m = m.to_numpy() & valid
        print(f"\n=== {name} {y}: {int(m.sum()):,} spikes ===")
        print(f"  {'arm':<32}{'EV/unit':>9}{'win':>6}{'fired':>7}{'vs AGENT v1 (day boot)':>28}")
        for a, (net, flag) in out.items():
            leg = a.startswith("  short leg")
            mm = m & ~np.isnan(net)
            if leg:                                                 # the short leg alone: its own EV on the flips
                mm = m & flag & ~np.isnan(net)
                if mm.sum() < 5:
                    continue
                b = knobs.boot(net[mm], day[mm]); res[f"{name}|{y}|{a.strip()}"] = {"n": int(mm.sum()), "ev": float(net[mm].mean()), "boot": b}
                print(f"  {a:<32}{net[mm].mean()*100:>+8.2f}%{(net[mm]>0).mean()*100:>5.0f}%{int(mm.sum()):>7}   own EV {b[0]*100:+.2f}pp [{b[1]*100:+.2f},{b[2]*100:+.2f}]")
                continue
            b = knobs.boot((net - ref)[mm], day[mm])
            res[f"{name}|{y}|{a.strip()}"] = {"n": int(mm.sum()), "ev": float(net[mm].mean()), "win": float((net[mm] > 0).mean()), "fired": float(flag[mm].mean()), "vs_agent": b}
            print(f"  {a:<32}{net[mm].mean()*100:>+8.2f}%{(net[mm]>0).mean()*100:>5.0f}%{flag[mm].mean()*100:>6.0f}%   {b[0]*100:+.2f}pp [{b[1]*100:+.2f},{b[2]*100:+.2f}]")
    return res


def saved_model_rows(P, hi, lo, cl, vol, model):
    feats = [c for c in model["features"] if c not in model["path_features"]]
    X = P[feats].reset_index(drop=True); rows = []
    for i in range(len(P)):
        for t in CHECKPOINTS:
            if t - 1 >= hi.shape[1] or np.isnan(cl[i, t-1]):
                continue
            f = checkpoint_features(hi[i], lo[i], cl[i], vol[i], t)
            if f is None or not still_open(hi[i], lo[i], t, UP, DN):
                continue
            x = pd.DataFrame([{**f, **X.iloc[i].to_dict()}])[model["features"]].astype(float)
            rows.append({"i": i, "t": t, "p": float(model["model"].predict_proba(x)[:, 1][0]), "ret_now": f["ret_now"]})
    return pd.DataFrame(rows)


def main() -> int:
    results = {}
    # ---- Binance, walk-forward P(stop)
    P, hi, lo, cl, vol = knobs.load()
    brk, stop_at, win_at = knobs.bracket(hi, lo, cl)
    Rp = knobs.pstop_rows(P, hi, lo, cl, vol, stop_at, win_at)
    scored = np.isin(np.arange(len(P)), Rp.i.unique())
    out, valid = arms(P, hi, lo, cl, Rp)
    results.update(report("binance", P, out, valid & scored))
    # ---- venues, saved model
    model = joblib.load(_pl.Path(__file__).resolve().parents[2] / "live" / "models" / "agent_pstop.joblib")
    B = pd.read_parquet(OUT_DIR / "backfill_spikes.parquet"); parts = []
    for v in ("bybit", "okx", "aster"):
        Vr = pd.read_parquet(OUT_DIR / f"backfill_spikes_{v}.parquet"); Vr = Vr[Vr.res15.notna()]
        S = score_with_binance(Vr, B); Pv = S[S.pct_period >= POOL_PCT].sort_values("ts").reset_index(drop=True)
        O, H, L, C, Vv, Pv = build(Pv, v)
        k0 = 32; pe = Pv.entry_rel.to_numpy()
        hv = (1 + H[:, k0:])/(1 + pe[:, None]) - 1; lv = (1 + L[:, k0:])/(1 + pe[:, None]) - 1; cv = (1 + C[:, k0:])/(1 + pe[:, None]) - 1
        parts.append((Pv.assign(venue=v), hv, lv, cv, Vv[:, k0:]))
        print(f"  {v}: pool {len(Pv)}", flush=True)
    Pv = pd.concat([p[0] for p in parts], ignore_index=True).drop(columns=["month"], errors="ignore")
    hv = np.concatenate([p[1] for p in parts]); lv = np.concatenate([p[2] for p in parts]); cv = np.concatenate([p[3] for p in parts]); vv = np.concatenate([p[4] for p in parts])
    Rv = saved_model_rows(Pv, hv, lv, cv, vv, model)
    outv, validv = arms(Pv, hv, lv, cv, Rv)
    results.update(report("3 venues", Pv, outv, validv))
    (OUT_DIR / "flip_pyramid.json").write_text(json.dumps(results, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
