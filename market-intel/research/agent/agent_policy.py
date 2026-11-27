#!/usr/bin/env python3
"""
Agent steps 3+4: cut the dump, let the runner run -- on the >=0.85 pool.

    python research/agent/agent_policy.py [--entry IMMEDIATE]

Built on the exact minute paths (build_paths.py). Entry = mid of the bar after
the spike unless told otherwise. From there the agent looks at the position at
checkpoints t = 5, 15, 30, 60, 120, 240, 480, 720 min and may act.

DUMP MODEL. At each checkpoint, a GBM (walk-forward: months < M) predicts
P(stop) = the position reaches -15% from entry before +15%, judged from t on
within the 24h window. Inputs: the path so far (P&L now, max/min so far,
drawdown from the peak, minutes since the peak, 5/15-min returns, volume now
vs the spike bar, share of minutes above entry, range so far) + the spike's own
features + its score percentile.

POLICIES (all per spike, funding 0.03%/day and fee 0.08% charged):
  BRACKET          +15/-15 first-touch, 24h, else close        (today's rule)
  TRAIL15          stop 15% below the running peak, 7 days      (won the pool in both years)
  CUT(th)+BRACKET  exit at the checkpoint close when P(stop) > th, else BRACKET
  CUT(th)+TRAIL15  exit at the checkpoint close when P(stop) > th, else TRAIL15   <- agent v1

JUDGED on what the user asked for, not EV alone: EV per trade, win rate, the
average loss on losing trades, the worst 5% of outcomes, max drawdown of a
flat-stake equity curve, and the share of the bracket's winners' payoff kept.
th is swept on a fixed grid (walk-forward, no selection) AND chosen on month
M-1 (selection out of sample). Per year and pooled, day bootstrap vs BRACKET.
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import argparse
import warnings

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import roc_auc_score

from predict5 import FEATS
from vss.config import OUT_DIR

warnings.filterwarnings("ignore")
import os as _os
FEE, FUND = float(_os.environ.get("AGENT_FEE", "0.0008")), 0.0003   # AGENT_FEE: slippage sensitivity
DAYB = 1440
T = (5, 15, 30, 60, 120, 240, 480, 720)
UP, DN, TR = 0.15, -0.15, 0.15
THS = (0.2, 0.25, 0.3, 0.35, 0.4, 0.5)
CUT_MIN_T = int(_os.environ.get("CUT_MIN_T", "0"))   # P(stop) base is ~12%; 0.5+ almost never fires (first run cut 0-6%)
GBM = dict(max_depth=3, max_iter=300, learning_rate=0.04, min_samples_leaf=40, l2_regularization=1.0, random_state=0)
PATH = ["ret_now", "max_sf", "min_sf", "dd_peak", "min_since_peak", "p_r5", "p_r15", "above_share", "rng_sf", "vol5", "vol15", "t"]


def first_touch(hi, lo, up, dn):
    u = np.flatnonzero(hi >= up); d = np.flatnonzero(lo <= dn)
    fu = u[0] if len(u) else None; fd = d[0] if len(d) else None
    if fd is not None and (fu is None or fd <= fu):
        return "stop", fd
    return ("win", fu) if fu is not None else ("none", None)


def main() -> int:
    ap = argparse.ArgumentParser(); ap.add_argument("--entry", default="IMMEDIATE"); a = ap.parse_args()
    z = np.load(OUT_DIR / "agent_paths.npz"); H, L, C, V, pre = z["H"], z["L"], z["C"], z["V"], int(z["pre"])
    P = pd.read_parquet(OUT_DIR / "agent_pool.parquet")
    P["year"] = np.where(P.month < "2026-01", "2024-25", "2026"); P["day"] = P.ts // 86_400_000
    e = pre + 1; k0 = e + 1                                   # position path starts the bar after entry
    n = len(P); pe = P.entry_rel.to_numpy()
    # entry-relative paths
    hi = (1 + H[:, k0:])/(1 + pe[:, None]) - 1; lo = (1 + L[:, k0:])/(1 + pe[:, None]) - 1; cl = (1 + C[:, k0:])/(1 + pe[:, None]) - 1
    vol = V[:, k0:]
    # --- base outcomes per spike ---
    brk = np.full(n, np.nan); brk_d = np.full(n, np.nan); trl = np.full(n, np.nan); trl_d = np.full(n, np.nan); stop_at = np.full(n, np.nan); win_at = np.full(n, np.nan)
    for i in range(n):
        h24, l24 = hi[i, :DAYB], lo[i, :DAYB]
        if np.isnan(h24).sum() > 40:
            continue
        res, j = first_touch(h24, l24, UP, DN)
        u = np.flatnonzero(h24 >= UP); d = np.flatnonzero(l24 <= DN)
        win_at[i] = u[0] if len(u) else np.nan; stop_at[i] = d[0] if len(d) else np.nan
        if res == "stop":
            brk[i], brk_d[i] = DN, (j + 1)/DAYB
        elif res == "win":
            brk[i], brk_d[i] = UP, (j + 1)/DAYB
        else:
            last = np.flatnonzero(~np.isnan(C[i, k0:k0+DAYB]))[-1]; brk[i], brk_d[i] = cl[i, last], (last + 1)/DAYB
        hh, ll = hi[i], lo[i]; ok = ~np.isnan(hh); hh, ll = hh[ok], ll[ok]
        peak_prev = np.concatenate([[0.0], np.maximum.accumulate(hh)[:-1]])
        br = np.flatnonzero(ll <= peak_prev - TR)
        if len(br):
            trl[i], trl_d[i] = peak_prev[br[0]] - TR, (br[0] + 1)/DAYB
        else:
            cc = cl[i][ok]; trl[i], trl_d[i] = cc[-1], len(hh)/DAYB
    valid = ~np.isnan(brk)
    P = P[valid].reset_index(drop=True); hi, lo, cl, vol = hi[valid], lo[valid], cl[valid], vol[valid]
    brk, brk_d, trl, trl_d, stop_at, win_at = (x[valid] for x in (brk, brk_d, trl, trl_d, stop_at, win_at))
    brk_net = brk - FEE - FUND*brk_d; trl_net = trl - FEE - FUND*trl_d
    n = len(P); print(f"{n:,} pool spikes with a full 24h path  ({(P.year=='2024-25').sum():,} 2024-25, {(P.year=='2026').sum():,} 2026)")

    # --- checkpoint rows: open under the bracket at t, path features, forward label ---
    rows = []
    for tt in T:
        open_ = ~((stop_at < tt) | (win_at < tt))              # neither level touched before bar tt
        for i in np.flatnonzero(open_):
            k = tt - 1
            if np.isnan(cl[i, k]):
                continue
            ch = cl[i, :tt]; hh = hi[i, :tt]
            pk = int(np.argmax(hh))
            rows.append({"i": i, "t": tt, "ret_now": cl[i, k], "max_sf": hh.max(), "min_sf": lo[i, :tt].min(),
                         "dd_peak": (1 + cl[i, k])/(1 + hh.max()) - 1, "min_since_peak": tt - 1 - pk,
                         "p_r5": cl[i, k] - (cl[i, k-5] if tt > 5 else 0.0), "p_r15": cl[i, k] - (cl[i, k-15] if tt > 15 else 0.0),
                         "above_share": float((ch > 0).mean()), "rng_sf": hh.max() - lo[i, :tt].min(),
                         "vol5": float(np.nanmean(vol[i, max(0, tt-5):tt])), "vol15": float(np.nanmean(vol[i, max(0, tt-15):tt])),
                         "y_stop": int(not np.isnan(stop_at[i]) and (np.isnan(win_at[i]) or stop_at[i] <= win_at[i]))})
    R = pd.DataFrame(rows)
    R = R.merge(P[["month", "year", "pct_period"] + FEATS].reset_index().rename(columns={"index": "i"}), on="i")
    X_COLS = PATH + FEATS + ["pct_period"]
    print(f"{len(R):,} checkpoint rows; P(stop from here) base {R.y_stop.mean()*100:.1f}%")

    # --- walk-forward P(stop) ---
    R["p"] = np.nan
    months = sorted(R.month.unique())
    for M in months[3:]:
        tr = R[R.month < M]; te = R.index[R.month == M]
        if len(tr) < 300 or not len(te) or tr.y_stop.nunique() < 2:
            continue
        m = HistGradientBoostingClassifier(**GBM).fit(tr[X_COLS].astype(float), tr.y_stop)
        R.loc[te, "p"] = m.predict_proba(R.loc[te, X_COLS].astype(float))[:, 1]
    Rp = R[R.p.notna()]
    print("\n=== dump model: AUC of P(stop) by checkpoint (walk-forward) ===")
    print("  " + "  ".join(f"t={tt}: {roc_auc_score(g.y_stop, g.p):.3f} (n={len(g)})" for tt, g in Rp.groupby("t") if g.y_stop.nunique() > 1))

    # --- policies ---
    scored_spikes = Rp.i.unique()
    def policy(th, runner):
        """realized net return per spike; cut at the first checkpoint with p > th."""
        real = (trl_net if runner else brk_net).copy(); hold = (trl_d if runner else brk_d).copy(); cut = np.zeros(n, bool)
        for i, g in Rp.sort_values("t").groupby("i", sort=False):
            hit = g[(g.p > th) & (g.t >= CUT_MIN_T)]      # CUT_MIN_T: no cut before this checkpoint
            if len(hit):
                r = hit.iloc[0]; tt = int(r.t)
                real[i] = r.ret_now - FEE - FUND*tt/DAYB; hold[i] = tt/DAYB; cut[i] = True
        return real, hold, cut

    def report(name, real, hold, cut, mask):
        r = real[mask]; b = brk_net[mask]; w = b >= UP - 0.01
        losers = r < 0
        eq = np.cumprod(1 + 0.02*r[np.argsort(P.ts.to_numpy()[mask])]); dd = (1 - eq/np.maximum.accumulate(eq)).max()
        kept = r[w].sum()/b[w].sum()*100 if w.sum() else float("nan")
        return (f"  {name:<22} EV {r.mean()*100:+6.2f}%  win {(r>0).mean()*100:4.0f}%  avg loss {r[losers].mean()*100 if losers.any() else 0:+6.2f}%  "
                f"worst5% {np.percentile(r,5)*100:+6.2f}%  maxDD(2%) {dd*100:5.1f}%  winners' payoff kept {kept:4.0f}%  cut {cut[mask].mean()*100:3.0f}%  hold {np.mean(hold[mask]):.2f}d")

    def boot(real, mask, n_=1500):
        rng = np.random.default_rng(0); d = pd.Series((real - brk_net)[mask]).groupby(P.day.to_numpy()[mask]).agg(["sum", "size"]); out = []
        for _ in range(n_):
            s = d.loc[rng.choice(d.index, len(d), replace=True)]; out.append(s["sum"].sum()/s["size"].sum())
        lo_, hi_ = np.percentile(out, [2.5, 97.5]); return f"vs BRACKET {np.mean(out)*100:+.2f}pp [{lo_*100:+.2f},{hi_*100:+.2f}]{'+' if lo_ > 0 else '-' if hi_ < 0 else '~'}"

    in_scored = np.isin(np.arange(n), scored_spikes)
    for y in ("2024-25", "2026", "pooled"):
        mask = in_scored & ((P.year == y).to_numpy() if y != "pooled" else True)
        print(f"\n=== {y}: {int(mask.sum()):,} spikes (months with a walk-forward model) ===")
        print(report("BRACKET +15/-15", brk_net, brk_d, np.zeros(n, bool), mask))
        print(report("TRAIL15 (7d)", trl_net, trl_d, np.zeros(n, bool), mask) + "   " + boot(trl_net, mask))
        for th in THS:
            r, h, c = policy(th, runner=False); print(report(f"CUT>{th}+BRACKET", r, h, c, mask) + "   " + boot(r, mask))
        for th in THS:
            r, h, c = policy(th, runner=True); print(report(f"CUT>{th}+TRAIL15", r, h, c, mask) + "   " + boot(r, mask))

    # th chosen on month M-1, applied to M (agent v1 = CUT+TRAIL15)
    print("\n=== agent v1 = CUT(th)+TRAIL15 with th chosen on the previous month (selection out of sample) ===")
    real_sel = trl_net.copy(); hold_sel = trl_d.copy(); cut_sel = np.zeros(n, bool); chosen = {}
    mlist = [M for M in months if (R.month == M).any() and R[R.month == M].p.notna().any()]
    for j, M in enumerate(mlist[1:], 1):
        prev = mlist[j-1]; pm = (P.month == prev).to_numpy()
        best = max(THS, key=lambda th: policy(th, True)[0][pm].mean() - 0.5*abs(policy(th, True)[0][pm][policy(th, True)[0][pm] < 0].mean() if (policy(th, True)[0][pm] < 0).any() else 0))
        chosen[M] = best; r, h, c = policy(best, True); mm = (P.month == M).to_numpy()
        real_sel[mm], hold_sel[mm], cut_sel[mm] = r[mm], h[mm], c[mm]
    sel_mask = np.isin(P.month.to_numpy(), mlist[1:])
    print(f"  th by month: {chosen}")
    for y in ("2024-25", "2026", "pooled"):
        mask = sel_mask & ((P.year == y).to_numpy() if y != "pooled" else True)
        if mask.sum() < 50:
            continue
        print(f"  [{y}]"); print(report("BRACKET +15/-15", brk_net, brk_d, np.zeros(n, bool), mask))
        print(report("agent v1", real_sel, hold_sel, cut_sel, mask) + "   " + boot(real_sel, mask))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
