#!/usr/bin/env python3
"""
No time cap: hold until a fixed or trailing stop hits. Does it beat the 24h bracket?

    python research/exit_path/nocap_race.py

The user's proposal: drop the target and the clock, exit only on a stop. The
24h window is already known to truncate winners (big pumps peak on days 4-7),
and 51% of positions hit neither +10% nor -5% inside 24h. What is not known is
what a stop-only rule pays once funding and capital lock are counted.

Arms (fixed before running), each over a 7-day and a 14-day horizon:
  B24      +10/-5 inside 24h (today's judging rule); B24_15 = +15/-15
  FIX_s    stop s% below entry, no target; exit at the horizon close if never hit
  TRAIL_x  stop x% below the running peak (initial stop x% below entry)
  HYB      the higher of a -5% hard stop and a -15% trail
Rules: entry = mid of the bar after the spike; a bar whose low reaches the
stop exits AT the stop; a trail is measured against the peak BEFORE that bar
(the breach is assumed to come before any new high); funding 0.03%/day and a
0.08% round-trip fee are charged to every arm. Spikes whose horizon runs past
the stored data are excluded from that horizon (right-censoring, not guessed).

Judged per score band on EV per trade AND EV per capital-day (a position open
for five days blocks five days of spikes), with a day bootstrap against B24
in the 0.95-0.98 band and month-by-month signs.
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import numpy as np
import pandas as pd

from live.common import MIN
from vss import klines

GATE = _pl.Path(__file__).resolve().parents[2] / "data/clm_gate"   # was ../clm/spikes/data_gate
OUT = _pl.Path(__file__).resolve().parents[2] / "out" / "nocap_race.parquet"
DAY_BARS = 1440
HORIZONS = {"7d": 7*DAY_BARS, "14d": 14*DAY_BARS}
FUNDING_PER_DAY, FEE = 0.0003, 0.0008
BANDS = [(-1, 0.85, "<0.85"), (0.85, 0.90, "0.85-0.89"), (0.90, 0.95, "0.90-0.94"), (0.95, 0.99, "0.95-0.98"), (0.99, 1.01, "0.99+")]


def first_idx(cond: np.ndarray):
    i = int(np.argmax(cond)); return i if cond[i] else None


def bracket(hi, lo, cl, up, dn, H):
    hi, lo, cl = hi[:H], lo[:H], cl[:H]
    fu, fd = first_idx(hi >= up), first_idx(lo <= dn)
    if fd is not None and (fu is None or fd <= fu):
        return dn, fd + 1
    if fu is not None:
        return up, fu + 1
    return float(cl[-1]), H


def stop_rule(hi, lo, cl, level: np.ndarray, H):
    """level[j] = stop level in force during bar j. Exit at the level when the low reaches it."""
    j = first_idx(lo[:H] <= level[:H])
    return (float(level[j]), j + 1) if j is not None else (float(cl[H-1]), H)


def race(sym, spikes):
    try:
        d = klines.load("um", sym)
    except Exception:                                           # noqa: BLE001
        return []
    if d is None or d.empty:
        return []
    t = d.ts.to_numpy(); Hh = d.high.to_numpy(float); Ll = d.low.to_numpy(float); C = d.close.to_numpy(float)
    out = []
    for r in spikes.itertuples(index=False):
        ts = int(r.ts); i = int(np.searchsorted(t, ts))
        if i >= len(t) or t[i] != ts:
            continue
        e = i + 1
        if e >= len(t) or t[e] != ts + MIN:
            continue
        en = (Hh[e] + Ll[e])/2
        if not np.isfinite(en) or en <= 0:
            continue
        m0 = e + 1
        for hname, H in HORIZONS.items():
            j = int(np.searchsorted(t, ts + (H + 2)*MIN))
            if j - m0 < int(0.97*H):                            # horizon not (sufficiently) in the store
                continue
            hi = Hh[m0:m0+H]/en - 1; lo = Ll[m0:m0+H]/en - 1; cl = C[m0:m0+H]/en - 1
            n = len(hi)
            peak_prev = np.concatenate([[0.0], np.maximum.accumulate(hi)[:-1]])   # peak BEFORE each bar
            arms = {"B24": bracket(hi, lo, cl, 0.10, -0.05, DAY_BARS), "B24_15": bracket(hi, lo, cl, 0.15, -0.15, DAY_BARS)}
            for s in (0.05, 0.10, 0.15):
                arms[f"FIX_{int(s*100)}"] = stop_rule(hi, lo, cl, np.full(n, -s), n)
            for x in (0.10, 0.15, 0.20):
                arms[f"TRAIL_{int(x*100)}"] = stop_rule(hi, lo, cl, peak_prev - x, n)
            arms["HYB"] = stop_rule(hi, lo, cl, np.maximum(-0.05, peak_prev - 0.15), n)
            row = {"id": r.id, "horizon": hname, "peak_h": float(hi.max()), "peak_24": float(hi[:DAY_BARS].max())}
            for a, (pay, bars) in arms.items():
                days = bars/DAY_BARS
                row[f"{a}_pay"] = pay - FEE - FUNDING_PER_DAY*days
                row[f"{a}_days"] = days
                row[f"{a}_open"] = bars == (DAY_BARS if a.startswith("B24") else n) and pay == float(cl[(DAY_BARS if a.startswith("B24") else n) - 1])
            out.append(row)
    return out


def band_of(b):
    for lo, hi, name in BANDS:
        if lo <= b < hi:
            return name
    return "?"


def boot(X, a, ref="B24", n=2000):
    rng = np.random.default_rng(0); days = X.day.unique()
    g = X.groupby("day").agg(da=(f"{a}_pay", "sum"), dr=(f"{ref}_pay", "sum"), ca=(f"{a}_days", "sum"), cr=(f"{ref}_days", "sum"), k=("id", "size"))
    out_t, out_c = [], []
    for _ in range(n):
        s = g.loc[rng.choice(days, len(days), replace=True)]
        out_t.append(s.da.sum()/s.k.sum() - s.dr.sum()/s.k.sum())
        out_c.append(s.da.sum()/s.ca.sum() - s.dr.sum()/s.cr.sum())
    f = lambda o: (float(np.mean(o)), float(np.percentile(o, 2.5)), float(np.percentile(o, 97.5)))   # noqa: E731
    return f(out_t), f(out_c)


def main() -> int:
    import os
    meta = pd.read_parquet(os.environ.get("NOCAP_META", str(GATE / "meta.parquet")))
    print(f"meta: {os.environ.get('NOCAP_META', 'gate')}  {len(meta):,} spikes")
    rows = []
    for n_, (sym, g) in enumerate(meta.groupby("symbol"), 1):
        rows += race(sym, g)
        if n_ % 120 == 0:
            print(f"  {n_} symbols, {len(rows):,} rows", flush=True)
    R = pd.DataFrame(rows).merge(meta[["id", "ts", "month", "bench", "res"]], on="id")
    R["band"] = R.bench.map(band_of); R["day"] = R.ts // 86_400_000
    import os as _o
    tag = _pl.Path(_o.environ.get("NOCAP_META", "gate")).stem.replace("nocap_meta_", "")
    R.to_parquet(OUT.with_name(f"nocap_race_{tag}.parquet"))
    arms = ["B24", "B24_15", "FIX_5", "FIX_10", "FIX_15", "TRAIL_10", "TRAIL_15", "TRAIL_20", "HYB"]

    for hname in HORIZONS:
        X = R[R.horizon == hname]
        print(f"\n################ horizon {hname}: {len(X):,} spikes with full coverage ({X.month.min()}..{X.month.max()}) ################")
        print("how much tail lives beyond 24h (median / p90 of the peak, by band):")
        for _, _, b in BANDS[1:]:
            g = X[X.band == b]
            if len(g):
                print(f"  {b:<10} n={len(g):>4}  peak 24h {g.peak_24.median()*100:5.1f}% / {g.peak_24.quantile(.9)*100:5.1f}%   "
                      f"peak {hname} {g.peak_h.median()*100:5.1f}% / {g.peak_h.quantile(.9)*100:5.1f}%   "
                      f"share whose {hname} peak is >=1.5x the 24h peak: {(g.peak_h >= 1.5*g.peak_24.clip(lower=0.01)).mean()*100:.0f}%")
        for _, _, b in BANDS[1:]:
            g = X[X.band == b]
            if len(g) < 30:
                continue
            print(f"\n  band {b} (n={len(g)}):  {'arm':<9}{'EV/trade':>10}{'win%':>7}{'med days':>9}{'EV/cap-day':>11}{'p90':>8}{'max':>7}{'open@end':>9}")
            for a in arms:
                p, dd = g[f"{a}_pay"], g[f"{a}_days"]
                print(f"  {'':<22}{a:<9}{p.mean()*100:>+9.2f}%{(p > 0).mean()*100:>6.0f}%{dd.median():>9.2f}{p.sum()/dd.sum()*100:>+10.3f}%"
                      f"{p.quantile(.9)*100:>+7.1f}%{p.max()*100:>+6.0f}%{g[f'{a}_open'].mean()*100:>8.0f}%")
        g99 = X[X.band == "0.99+"]
        if len(g99) >= 30:
            print(f"\n  TOP 1% (0.99+) vs B24_15 -- the shipped bracket -- day bootstrap (n={len(g99)}):  arm   EV/trade diff [95% CI]      EV/cap-day diff [95% CI]")
            for a in ("B24", "TRAIL_15", "TRAIL_20", "HYB", "FIX_5"):
                (mt, lt, ht), (mc, lc, hc) = boot(g99, a, ref="B24_15")
                vt = "+" if lt > 0 else "-" if ht < 0 else "~"; vc = "+" if lc > 0 else "-" if hc < 0 else "~"
                print(f"  {'':<60}{a:<9}{mt*100:>+6.2f}pp [{lt*100:+.2f},{ht*100:+.2f}]{vt}   {mc*100:>+7.3f}pp [{lc*100:+.3f},{hc*100:+.3f}]{vc}")
        g = X[X.band == "0.95-0.98"]
        if len(g) >= 30:
            print(f"\n  0.95-0.98 vs B24, day bootstrap (n={len(g)}):  arm   EV/trade diff [95% CI]      EV/cap-day diff [95% CI]")
            for a in arms[1:]:
                (mt, lt, ht), (mc, lc, hc) = boot(g, a)
                vt = "+" if lt > 0 else "-" if ht < 0 else "~"; vc = "+" if lc > 0 else "-" if hc < 0 else "~"
                print(f"  {'':<44}{a:<9}{mt*100:>+6.2f}pp [{lt*100:+.2f},{ht*100:+.2f}]{vt}   {mc*100:>+7.3f}pp [{lc*100:+.3f},{hc*100:+.3f}]{vc}")
            print("  monthly sign of (arm - B24) EV/trade in 0.95-0.98:")
            for a in ("FIX_5", "TRAIL_15", "TRAIL_20", "HYB"):
                sg = g.groupby("month").apply(lambda m: (m[f"{a}_pay"] - m.B24_pay).mean()*100, include_groups=False)
                print(f"    {a:<9} " + " ".join(f"{mm[5:]}:{v:+.1f}" for mm, v in sg.items()) + f"   >=0 in {(sg >= 0).sum()}/{len(sg)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
