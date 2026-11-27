#!/usr/bin/env python3
"""
Agent step 2: the best entry on the >=0.85 pool.

    python research/agent/entry_policies.py

Fixed entry rules scored on the exact minute paths (build_paths.py), 24
months, per year. Every variant uses the SAME exit so only the entry differs:
  main exit    +15/-15 first-touch from the actual entry price, 24h, else close
  runner exit  trail 15% below the running peak, up to 7 days (the exit that
               beat the bracket in this pool)
Fee 0.08% round trip and funding 0.03%/day are charged.

Entry variants (bar 0 = the spike bar; "e" = the bar after it):
  IMMEDIATE      mid of bar e (today's rule)
  CONFIRM t/x    at the close t minutes after the spike, only if price >= IMMEDIATE entry + x
  VOLCONF 15     at +15 min, only if volume over the last 5 bars >= 20% of the spike bar
  PULLBACK y/T   limit at IMMEDIATE entry - y, filled if the low touches it within T min
Skipped signals pay nothing, so two views are reported: EV per TRADE (what a
taken trade earns) and EV per SIGNAL (what the rule earns from the pool at
equal exposure -- the fair comparison between selective and non-selective
entries). Day bootstrap of (variant - IMMEDIATE) per signal.
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import numpy as np
import pandas as pd

from vss.config import OUT_DIR

FEE, FUND = 0.0008, 0.0003
DAYB = 1440


def load():
    z = np.load(OUT_DIR / "agent_paths.npz")
    P = pd.read_parquet(OUT_DIR / "agent_pool.parquet")
    return P, z["O"], z["H"], z["L"], z["C"], z["V"], int(z["pre"])


def bracket(H, L, C, k, pe, up=0.15, dn=-0.15):
    """first-touch from bar k+1 for 24h; prices relative to spike close -> relative to entry pe."""
    hi = (1 + H[k+1:k+1+DAYB])/(1 + pe) - 1; lo = (1 + L[k+1:k+1+DAYB])/(1 + pe) - 1
    ok = ~np.isnan(hi)
    if ok.sum() < DAYB - 40:
        return np.nan, np.nan
    u = np.flatnonzero(hi >= up); d = np.flatnonzero(lo <= dn)
    fu = u[0] if len(u) else None; fd = d[0] if len(d) else None
    if fd is not None and (fu is None or fd <= fu):
        return dn, (fd + 1)/DAYB
    if fu is not None:
        return up, (fu + 1)/DAYB
    last = np.flatnonzero(ok)[-1]
    return (1 + C[k+1+last])/(1 + pe) - 1, (last + 1)/DAYB


def trail(H, L, C, k, pe, x=0.15):
    hi = (1 + H[k+1:])/(1 + pe) - 1; lo = (1 + L[k+1:])/(1 + pe) - 1
    ok = ~np.isnan(hi)
    if ok.sum() < DAYB - 40:
        return np.nan, np.nan
    hi, lo = hi[ok], lo[ok]
    peak_prev = np.concatenate([[0.0], np.maximum.accumulate(hi)[:-1]])
    br = np.flatnonzero(lo <= peak_prev - x)
    if len(br):
        j = br[0]; return peak_prev[j] - x, (j + 1)/DAYB
    cl = (1 + C[k+1:])/(1 + pe) - 1; cl = cl[~np.isnan(cl)]
    return cl[-1], len(hi)/DAYB


def entries(P, H, L, C, V, pre):
    e = pre + 1
    out = {}
    out["IMMEDIATE"] = [(e, pe) for pe in P.entry_rel]
    for t in (5, 15, 30):
        for x in (0.0, 0.01):
            out[f"CONFIRM {t}m/+{x*100:.0f}%"] = [(e + t, C[i, e + t]) if (not np.isnan(C[i, e + t]) and C[i, e + t] >= P.entry_rel[i] + x) else None
                                                 for i in range(len(P))]
    out["VOLCONF 15m"] = [(e + 15, C[i, e + 15]) if (np.nanmean(V[i, e+11:e+16]) >= 0.20 and not np.isnan(C[i, e + 15])) else None
                          for i in range(len(P))]
    # the limit is defined from bar e's mid, so the fill window must start at e+1 (no look-ahead);
    # "touch" fills when the low reaches the limit, "through" only when it trades 0.1% past it
    for y in (0.01, 0.02, 0.03):
        for T in (30, 120):
            for mode, margin in (("touch", 0.0), ("through", 0.001)):
                col = []
                for i in range(len(P)):
                    lim = P.entry_rel[i] - y; w = L[i, e+1:e+1+T]
                    hit = np.flatnonzero(w <= lim - margin)
                    col.append((e + 1 + hit[0], lim) if len(hit) else None)
                out[f"PULL -{y*100:.0f}%/{T}m {mode}"] = col
    return out


def main() -> int:
    P, O, H, L, C, V, pre = load()
    P["year"] = np.where(P.month < "2026-01", "2024-25", "2026"); P["day"] = P.ts // 86_400_000
    print(f"{len(P):,} pool spikes (>=0.85): " + ", ".join(f"{y} {n:,}" for y, n in P.year.value_counts().sort_index().items()))
    E = entries(P, H, L, C, V, pre)
    res = {}
    for name, ent in E.items():
        pb = np.full(len(P), np.nan); pt = np.full(len(P), np.nan); db = np.full(len(P), np.nan); dt = np.full(len(P), np.nan)
        for i, x in enumerate(ent):
            if x is None:
                continue
            k, pe = x
            pay, d = bracket(H[i], L[i], C[i], k, pe)
            if not np.isnan(pay):
                pb[i] = pay - FEE - FUND*d; db[i] = d
            pay, d = trail(H[i], L[i], C[i], k, pe)
            if not np.isnan(pay):
                pt[i] = pay - FEE - FUND*d; dt[i] = d
        res[name] = (pb, pt, db, dt)

    rng = np.random.default_rng(0)
    for y in ("2024-25", "2026", "pooled"):
        m = (P.year == y).to_numpy() if y != "pooled" else np.ones(len(P), bool)
        days = P.day[m].unique()
        base_b = np.nan_to_num(res["IMMEDIATE"][0][m]); base_t = np.nan_to_num(res["IMMEDIATE"][1][m])
        print(f"\n=== {y}: {int(m.sum()):,} signals ===")
        print(f"  {'entry':<20}{'entered':>8} | {'+15/-15: EV/trade':>18}{'win':>6}{'EV/signal':>11}{'vs IMM [95% CI]':>22} | {'trail15: EV/trade':>18}{'win':>6}{'EV/signal':>11}{'vs IMM [95% CI]':>22}")
        for name, (pb, pt, db, dt) in res.items():
            b, t = pb[m], pt[m]; taken = ~np.isnan(b)
            def ci(arr, base):
                d = np.nan_to_num(arr) - base; dd = pd.Series(d).groupby(P.day[m].to_numpy()).sum(); cnt = pd.Series(d).groupby(P.day[m].to_numpy()).size()
                bs = []
                for _ in range(1000):
                    pick = rng.choice(dd.index, len(dd), replace=True); bs.append(dd.loc[pick].sum()/cnt.loc[pick].sum())
                return np.mean(bs), np.percentile(bs, 2.5), np.percentile(bs, 97.5)
            if name == "IMMEDIATE":
                cb = ct = ""
            else:
                mb, lb, hb = ci(b, base_b); mt, lt, ht = ci(t, base_t)
                cb = f"{mb*100:+.2f} [{lb*100:+.2f},{hb*100:+.2f}]{'+' if lb > 0 else '-' if hb < 0 else '~'}"
                ct = f"{mt*100:+.2f} [{lt*100:+.2f},{ht*100:+.2f}]{'+' if lt > 0 else '-' if ht < 0 else '~'}"
            print(f"  {name:<20}{taken.mean()*100:>7.0f}% | {np.nanmean(b)*100:>+17.2f}%{(b[taken] > 0).mean()*100:>5.0f}%{np.nan_to_num(b).mean()*100:>+10.2f}%{cb:>22} | "
                  f"{np.nanmean(t)*100:>+17.2f}%{(t[~np.isnan(t)] > 0).mean()*100:>5.0f}%{np.nan_to_num(t).mean()*100:>+10.2f}%{ct:>22}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
