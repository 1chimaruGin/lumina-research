#!/usr/bin/env python3
"""
§4.30 Every token is different — per-token exits: coin memory (a), volatility-scaled bracket (b),
learned per-spike exit chooser (c), and coin memory as information (d). Kill criteria: RESEARCH.md §4.30.

    python research/exit_path/per_token_exits.py
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1] / "data"))

import json
import warnings

import numpy as np
import pandas as pd
from scipy.stats import spearmanr
from sklearn.ensemble import HistGradientBoostingRegressor

from causal_pct import ALL
from live.common import MIN
from live.model import PARAMS
from vss import klines
from vss.config import OUT_DIR

warnings.filterwarnings("ignore")
WIN, DAY, FEE, SLIP, FUND8H, MAINT = 1440, 86_400_000, 0.0008, 0.0010, 0.0001, 0.005
DEV0 = "2025-03"
DEV1, HOLD1 = pd.Timestamp("2026-10-01", tz="UTC"), pd.Timestamp("2026-11-11", tz="UTC")
CM = ["cm_n", "cm_days", "cm_lo_med", "cm_hi_med", "cm_lo_last", "cm_hi_last", "cm_dump", "cm_ret_med", "cm_tr_last"]


# ---------------------------------------------------------------- paths for every spike
def all_paths(R: pd.DataFrame):
    f = OUT_DIR / "all_paths_24h.npz"
    if f.exists():
        z = np.load(f)
        if len(z["key"]) == len(R) and (z["key"] == R.ts.to_numpy()).all():
            return z["H"], z["L"], z["C"]
    H = np.full((len(R), WIN), np.nan, np.float32); L = H.copy(); C = H.copy()
    for n, (sym, g) in enumerate(R.groupby("symbol")):
        d = klines.load("um", sym)
        if d is None or d.empty:
            continue
        t = d.ts.to_numpy(); h = d.high.to_numpy(float); l = d.low.to_numpy(float); c = d.close.to_numpy(float)
        for idx, ts in zip(g.index, g.ts):
            i = int(np.searchsorted(t, ts)); j0 = i + 2
            if j0 + WIN > len(t) or t[i] != ts or t[i+1] != ts + MIN or t[j0+WIN-1] - t[j0] != (WIN-1)*MIN:
                continue
            e = (h[i+1] + l[i+1])/2
            H[idx] = h[j0:j0+WIN]/e - 1; L[idx] = l[j0:j0+WIN]/e - 1; C[idx] = c[j0:j0+WIN]/e - 1
        if n % 100 == 0:
            print(f"  paths {n} symbols", flush=True)
    np.savez_compressed(f, H=H, L=L, C=C, key=R.ts.to_numpy())
    return H, L, C


# ---------------------------------------------------------------- vectorised exits (long; pass mirrored paths for short)
def first(mask):
    any_ = mask.any(1)
    return np.where(any_, mask.argmax(1), WIN)


def bracket(H, L, C, tp, sl):
    """tp, sl: scalars or per-row arrays. Returns net payoff, exit bar, adverse excursion before exit."""
    tp = np.broadcast_to(np.asarray(tp, float), (len(H),))[:, None]; sl = np.broadcast_to(np.asarray(sl, float), (len(H),))[:, None]
    ft, fs = first(H >= tp), first(L <= -sl)
    stop = (fs <= ft) & (fs < WIN); take = ~stop & (ft < WIN)
    px = np.where(stop, -sl[:, 0] - SLIP, np.where(take, tp[:, 0], C[:, -1]))
    end = np.where(stop, fs, np.where(take, ft, WIN - 1))
    return px - FEE, end, mae(L, end)


def trail(H, L, C, w, sl=0.15):
    best = np.maximum(0.0, np.maximum.accumulate(H, axis=1))
    prev = np.concatenate([np.zeros((len(H), 1), H.dtype), best[:, :-1]], axis=1)
    stop = np.maximum(-sl, prev - w)
    fx = first(L <= stop)
    hit = fx < WIN
    px = np.where(hit, stop[np.arange(len(H)), np.minimum(fx, WIN - 1)] - SLIP, C[:, -1])
    end = np.where(hit, fx, WIN - 1)
    return px - FEE, end, mae(L, end)


def mae(L, end):
    m = np.where(np.arange(WIN)[None, :] <= end[:, None], L, np.inf)
    return m.min(1)


POLICIES = ([(f"B{int(tp*100)}/{int(sl*100)}", "b", tp, sl) for tp in (0.05, 0.10, 0.15, 0.25, 0.40) for sl in (0.05, 0.10, 0.15, 0.25)]
            + [(f"T{int(w*100)}", "t", w, 0.15) for w in (0.08, 0.15, 0.25)] + [("HOLD", "b", 10.0, 0.40)])


def policy_matrix(H, L, C, short=False):
    if short:
        H, L, C = -L, -H, -C
    out = {}
    for name, kind, a, b in POLICIES:
        out[("S" if short else "L") + name] = bracket(H, L, C, a, b) if kind == "b" else trail(H, L, C, a, b)
    return out


# ---------------------------------------------------------------- coin memory
def coin_memory(R: pd.DataFrame, lo, hi, dump, ret, tr15) -> pd.DataFrame:
    F = pd.DataFrame(np.nan, index=R.index, columns=CM)
    for sym, g in R.groupby("symbol"):
        g = g.sort_values("ts"); ix = g.index.to_numpy(); ts = g.ts.to_numpy()
        done = ts + DAY + 2*MIN                                   # window closed
        for k, i in enumerate(ix):
            prior = ix[:k][done[:k] <= ts[k]]
            prior = prior[np.isfinite(lo[prior])]
            F.at[i, "cm_n"] = len(prior)
            if len(prior) == 0:
                continue
            last = prior[np.argmax(R.ts.to_numpy()[prior])]
            F.loc[i, CM[1:]] = [(ts[k] - R.ts[last])/DAY, np.median(lo[prior]), np.median(hi[prior]), lo[last], hi[last],
                                np.mean(dump[prior]), np.median(ret[prior]), tr15[last]]
    return F


# ---------------------------------------------------------------- stats
def boot(x, day, n=2000, seed=0):
    rng = np.random.default_rng(seed); days = np.unique(day); idx = {d: np.flatnonzero(day == d) for d in days}
    return np.percentile([np.concatenate([x[idx[d]] for d in rng.choice(days, len(days))]).mean() for _ in range(n)], [2.5, 97.5])


def simulate(t_in, t_out, ret, f=0.10, max_open=10):
    eq = 1.0; open_ = []
    for i in np.argsort(t_in, kind="stable"):
        while open_ and open_[0][0] <= t_in[i]:
            _, m, rr = open_.pop(0); eq += m*rr
        if eq <= 1e-6:
            break
        m = f*eq
        if len(open_) >= max_open or sum(x[1] for x in open_) + m > eq:
            continue
        open_.append((t_out[i], m, ret[i])); open_.sort(key=lambda x: x[0])
    for _, m, rr in open_:
        eq += m*rr
    return eq


def money(P, px, end, mae_, mask):
    out = {}
    t_in = (P.ts.to_numpy()[mask]//60_000).astype(np.int64); t_out = t_in + 2 + end[mask]
    months = P.month.to_numpy()[mask]; mu = sorted(np.unique(months))
    for lev in (1, 3, 5):
        liq = mae_[mask] <= -(1/lev - MAINT)
        r = np.where(liq, -1.0, np.maximum(lev*px[mask] - lev*FUND8H*(end[mask]/480), -1.0))
        w = np.array([100*simulate(t_in[np.isin(months, mu[i:i+2])], t_out[np.isin(months, mu[i:i+2])], r[np.isin(months, mu[i:i+2])])
                      for i in range(len(mu) - 1)])
        out[f"{lev}x"] = {"median": float(np.median(w)), "ge1100": float(np.mean(w >= 1100)), "lt50": float(np.mean(w < 50)), "liq": float(liq.mean())}
    return out


def judge(P, name, px, end, mae_, base, mask, verbose=True):
    x = px[mask]; day = (P.ts.to_numpy()[mask]//DAY); yr = P.month.str[:4].to_numpy()[mask]
    lo, hi = boot(x, day); d = x - base[mask]; dlo, dhi = boot(d, day)
    years = {y: float(x[yr == y].mean()) for y in sorted(set(yr))}
    m = pd.Series(x).groupby(P.month.to_numpy()[mask]).mean()
    passed = bool(lo > 0 and d.mean() >= 0.005 and dlo > 0 and all(v > 0 for v in years.values()))
    mon = money(P, px, end, mae_, mask)
    if verbose:
        print(f"  {name:<34} n {mask.sum():>5}  EV {x.mean()*100:+.2f}% [{lo*100:+.2f},{hi*100:+.2f}]  vs T15 {d.mean()*100:+.2f}pp [{dlo*100:+.2f},{dhi*100:+.2f}]  "
              f"months+ {(m > 0).sum()}/{len(m)}  " + " ".join(f"{k} {v*100:+.2f}%" for k, v in years.items())
              + f"  | $100->2mo median 1x ${mon['1x']['median']:.0f} 3x ${mon['3x']['median']:.0f} 5x ${mon['5x']['median']:.0f}"
              f" (>=$1,100: {mon['5x']['ge1100']*100:.0f}% at 5x)" + ("   PASS" if passed else ""), flush=True)
    return {"n": int(mask.sum()), "ev": float(x.mean()), "lo": float(lo), "hi": float(hi), "vsT15": float(d.mean()),
            "vsT15_lo": float(dlo), "vsT15_hi": float(dhi), "years": years, "months_pos": int((m > 0).sum()), "months": int(len(m)),
            "money": mon, "pass": passed}


# ---------------------------------------------------------------- main
def main() -> int:
    R = pd.read_parquet(OUT_DIR / "direction_rows.parquet").sort_values("ts").reset_index(drop=True)
    print(f"{len(R):,} spikes; building 24 h paths ...", flush=True)
    H, L, C = all_paths(R)
    ok = np.isfinite(H).all(1) & np.isfinite(L).all(1) & np.isfinite(C).all(1)
    print(f"  full 24 h path: {ok.sum():,}", flush=True)
    H, L, C = np.nan_to_num(H), np.nan_to_num(L), np.nan_to_num(C)

    lo = np.where(ok, L.min(1), np.nan); hi = np.where(ok, H.max(1), np.nan); ret = np.where(ok, C[:, -1], np.nan)
    fd, fu = first(L <= -0.10), first(H >= 0.10)
    dump = np.where(ok, np.where((fd < WIN) & (fd <= fu), 1.0, np.where(fu < WIN, 0.0, 0.5)), np.nan)
    pol = policy_matrix(H, L, C); pol.update(policy_matrix(H, L, C, short=True))
    for k in pol:
        pol[k] = tuple(np.where(ok, a, np.nan) for a in pol[k])
    t15 = pol["LT15"][0]
    print("coin memory ...", flush=True)
    F = coin_memory(R, lo, hi, dump, ret, t15)
    R = pd.concat([R, F], axis=1)
    R["sig24"] = R.vol60*np.sqrt(WIN)

    t = pd.to_datetime(R.ts, unit="ms", utc=True)
    pool = (R.pct_m >= 0.85).to_numpy() & ok & R.lres.notna().to_numpy() & (R.month >= DEV0).to_numpy() & (t < HOLD1).to_numpy()
    dev = pool & (t < DEV1).to_numpy(); hold = pool & (t >= DEV1).to_numpy()
    print(f"pool A: dev {dev.sum():,}, Oct-Nov {hold.sum():,}; coin memory >=3 priors on {np.mean(R.cm_n.to_numpy()[dev] >= 3)*100:.0f}% of dev", flush=True)
    months = sorted(R.month[pool].unique())
    m0 = {M: int(pd.Timestamp(M + "-01", tz="UTC").timestamp()*1000) for M in months}
    res = {}

    # ---------- baselines
    print("\n=== baselines ===")
    bb = bracket(H, L, C, 0.15, 0.15)
    for lab, msk in (("DEV", dev), ("OCT-NOV", hold)):
        res[f"base_{lab}"] = {"bracket15": judge(R, f"{lab} fixed +-15 bracket", *bb, t15, msk),
                              "trail15": judge(R, f"{lab} trail 15 / stop 15", *pol["LT15"], t15, msk)}

    # ---------- 4.30a coin-memory exits
    print("\n=== 4.30a coin-memory exits ===")
    tp_a = np.full(len(R), 0.15); sl_a = np.full(len(R), 0.15)
    for M in months:
        prior = (R.ts.to_numpy() <= m0[M] - DAY) & ok
        g_hi, g_lo = np.median(hi[prior]), np.median(-lo[prior])
        te = (R.month == M).to_numpy() & (R.cm_n.to_numpy() >= 3)
        n = R.cm_n.to_numpy()[te]
        tp_a[te] = (n*R.cm_hi_med.to_numpy()[te] + 5*g_hi)/(n + 5)
        sl_a[te] = (n*(-R.cm_lo_med.to_numpy()[te]) + 5*g_lo)/(n + 5) + 0.02
    tp_a = np.clip(tp_a, 0.01, 5.0); sl_a = np.clip(sl_a, 0.01, 0.90)
    ca = bracket(H, L, C, tp_a, sl_a)
    print(f"  median TP {np.median(tp_a[dev])*100:.1f}% stop {np.median(sl_a[dev])*100:.1f}% (dev pool)")
    res["a"] = {lab: judge(R, f"{lab} coin-memory TP/stop", *ca, t15, msk) for lab, msk in (("DEV", dev), ("OCT-NOV", hold))}

    # ---------- 4.30b volatility-scaled bracket
    print("\n=== 4.30b volatility-scaled bracket ===")
    sig = R.sig24.to_numpy()
    grid = [(a, b) for a in (1, 2, 3, 5) for b in (1, 2, 3)]
    gp = {(a, b): bracket(H, L, C, a*sig, np.clip(b*sig, 0.03, 0.40)) for a, b in grid}
    poolall = (R.pct_m >= 0.85).to_numpy() & ok & R.lres.notna().to_numpy()
    px_b = np.full(len(R), np.nan); end_b = np.zeros(len(R), int); mae_b = np.zeros(len(R)); chosen = {}
    for M in months:
        tr = poolall & (R.ts.to_numpy() <= m0[M] - DAY)
        best = max(grid, key=lambda k: np.nanmean(gp[k][0][tr]))
        te = (R.month == M).to_numpy()
        px_b[te], end_b[te], mae_b[te] = gp[best][0][te], gp[best][1][te], gp[best][2][te]
        chosen[M] = f"{best[0]}σ/{best[1]}σ"
    print("  chosen each month: " + " ".join(f"{k[2:]}:{v}" for k, v in chosen.items()))
    print(f"  median σ24 on dev pool {np.median(sig[dev])*100:.1f}%")
    res["b"] = {lab: judge(R, f"{lab} vol-scaled (walk-forward a,b)", px_b, end_b, mae_b, t15, msk) for lab, msk in (("DEV", dev), ("OCT-NOV", hold))}
    res["b"]["chosen"] = chosen

    # ---------- 4.30d coin memory as information
    print("\n=== 4.30d coin memory as information (walk-forward GBM, out-of-fold Spearman on pool dev) ===")
    base_in = ALL + ["pct_m", "sig24"]
    def wf(cols, y):
        p = np.full(len(R), np.nan); X = R[cols].astype(float)
        for M in months:
            tr = (R.ts.to_numpy() <= m0[M] - DAY) & np.isfinite(y); te = (R.month == M).to_numpy() & pool
            p[te] = HistGradientBoostingRegressor(**PARAMS).fit(X[tr], y[tr]).predict(X[te])
        return p
    res["d"] = {}
    for tname, y in (("lo", lo), ("hi", hi), ("trail15", t15), ("dump_first", dump)):
        p0, p1 = wf(base_in, y), wf(base_in + CM, y)
        m = dev & np.isfinite(p0); yy = y[m]; day = R.ts.to_numpy()[m]//DAY
        r0, r1 = spearmanr(p0[m], yy).correlation, spearmanr(p1[m], yy).correlation
        rng = np.random.default_rng(0); days = np.unique(day); idx = {d: np.flatnonzero(day == d) for d in days}; diffs = []
        for _ in range(1000):
            s = np.concatenate([idx[d] for d in rng.choice(days, len(days))])
            diffs.append(spearmanr(p1[m][s], yy[s]).correlation - spearmanr(p0[m][s], yy[s]).correlation)
        dl, dh = np.percentile(diffs, [2.5, 97.5])
        print(f"  {tname:<10} without {r0:+.3f}  with coin memory {r1:+.3f}  Δ {r1 - r0:+.3f} [{dl:+.3f},{dh:+.3f}]"
              + ("  PASS" if (r1 - r0 >= 0.03 and dl > 0) else ""), flush=True)
        res["d"][tname] = {"rho0": r0, "rho1": r1, "lo": dl, "hi": dh, "pass": bool(r1 - r0 >= 0.03 and dl > 0)}

    # ---------- 4.30c learned per-spike exit chooser
    print("\n=== 4.30c learned per-spike exit chooser ===", flush=True)
    cols = base_in + CM; X = R[cols].astype(float)
    names = list(pol.keys())
    pred = {k: np.full(len(R), np.nan) for k in names}
    for M in months:
        tr = (R.ts.to_numpy() <= m0[M] - DAY) & ok; te = (R.month == M).to_numpy() & pool
        if not te.any():
            continue
        for k in names:
            pred[k][te] = HistGradientBoostingRegressor(**PARAMS).fit(X[tr], pol[k][0][tr]).predict(X[te])
        print(f"  {M}: trained on {int(tr.sum()):,}", flush=True)
    res["c"] = {}
    for setname, keys in (("long 24", [k for k in names if k[0] == "L"]), ("long+short 48", names)):
        Pm = np.column_stack([pred[k] for k in keys]); pick = np.nanargmax(np.where(np.isfinite(Pm), Pm, -9), axis=1)
        best_pred = np.nanmax(np.where(np.isfinite(Pm), Pm, -9), axis=1)
        A = [np.column_stack([pol[k][j] for k in keys])[np.arange(len(R)), pick] for j in range(3)]
        A[1] = A[1].astype(int)
        for lab, msk in (("DEV", dev), ("OCT-NOV", hold)):
            res["c"][f"{setname} {lab}"] = judge(R, f"{lab} chooser {setname}", *A, t15, msk)
            ab = msk & (best_pred > 0)
            if ab.sum() > 30:
                res["c"][f"{setname} {lab} abstain"] = judge(R, f"{lab} chooser {setname} abstain<=0", *A, t15, ab)
        vc = pd.Series(np.array(keys)[pick[dev]]).value_counts()
        print(f"  {setname}: policies picked on dev pool: " + ", ".join(f"{k} {v}" for k, v in vc.head(8).items()))
        res["c"][f"{setname} picks"] = vc.to_dict()
    # oracle (hindsight best policy per spike) to show the ceiling the chooser is chasing
    Pa = np.column_stack([pol[k][0] for k in names if k[0] == "L"])
    print(f"  hindsight ceiling (best long policy per spike, dev): {np.nanmax(Pa[dev], 1).mean()*100:+.2f}%/trade")
    res["oracle_long_dev"] = float(np.nanmax(Pa[dev], 1).mean())

    verdict = {k: bool(res[k]["DEV"]["pass"]) for k in ("a", "b")}
    verdict["c"] = bool(res["c"]["long 24 DEV"]["pass"])
    print("\nVERDICT (dev decides):", ", ".join(f"4.30{k} {'PASS' if v else 'FAIL'}" for k, v in verdict.items()),
          "| 4.30d info:", ", ".join(f"{k} {'PASS' if v['pass'] else 'fail'}" for k, v in res["d"].items()))
    res["verdict"] = verdict
    (OUT_DIR / "per_token_exits.json").write_text(json.dumps(res, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
