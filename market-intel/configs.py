#!/usr/bin/env python3
"""
Ten spike configurations, scored against each other.

    python configs.py --src year50 --thr 0.05

The two readings are bands, not a single floor. Four bands on each -- 50-100,
100-300, 300-1000, 1000+ -- make a sixteen-cell grid, of which five cells are
too thin to say anything about, and one of those is not thin by accident:

    5m / 1m  =  mean(v[1..10]) / v[1]

which is a statement about the single bar BEFORE the spike and nothing else. A
5m reading far above the 1m one means the preceding minute was dead; the other
way round means it was already busy. Since v[1] is itself one of the ten bars in
the average, 1m/5m can never exceed 10, so the "quiet previous bar, enormous
10-bar ratio" corner is close to arithmetically impossible rather than merely
rare. The ten configurations below are the populated part of that grid: four
matched pairs, three cold starts, two warm starts, and the production setting as
a control.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vss.config import OUT_DIR                                 # noqa: E402
from experiments import wilson, ztest, bh                      # noqa: E402

INF = float("inf")
E = [50, 100, 300, 1000, INF]
LAB = ["50–100×", "100–300×", "300–1k×", "1k+"]

CONFIGS = [
    ("A1", "Matched", "both 50–100×", (50, 100), (50, 100),
     "Entirely below the 100× floor every page so far has used."),
    ("A2", "Matched", "both 100–300×", (100, 300), (100, 300),
     "The bulk of what the production scan calls a spike."),
    ("A3", "Matched", "both 300–1,000×", (300, 1000), (300, 1000),
     "Large on both readings at once."),
    ("A4", "Matched", "both 1,000×+", (1000, INF), (1000, INF),
     "The extreme corner — a minute doing a thousand times its own recent average."),
    ("B1", "Cold start", "5m 100–300× · 1m 50–100×", (100, 300), (50, 100),
     "The 5m reading ahead of the 1m one: the preceding minute was quieter than "
     "the ten before it, so the spike arrives out of a lull."),
    ("B2", "Cold start", "5m 300–1k× · 1m 100–300×", (300, 1000), (100, 300),
     "The same shape, one band louder."),
    ("B3", "Cold start", "5m 1k+ · 1m 300–1k×", (1000, INF), (300, 1000),
     "The most extreme cold start with enough rows to measure."),
    ("C1", "Warm start", "5m 50–100× · 1m 100–300×", (50, 100), (100, 300),
     "The 1m reading ahead of the 5m one: the previous minute was already "
     "elevated, so this is the second leg of something building."),
    ("C2", "Warm start", "5m 100–300× · 1m 300–1k×", (100, 300), (300, 1000),
     "The same shape, one band louder."),
    ("D", "Control", "both ≥100× (production)", (100, INF), (100, INF),
     "What every page so far has scanned. It overlaps six of the nine above, so "
     "it is a reference line rather than a tenth independent test."),
]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default="year50")
    ap.add_argument("--thr", type=float, default=0.05)
    ap.add_argument("--min-qv", type=float, default=300_000.0)
    ap.add_argument("--out", default="configs")
    a = ap.parse_args()

    d = pd.read_csv(OUT_DIR / f"{a.src}.csv")
    d = d[(d.max_gain.notna()) & (d.qv >= a.min_qv)].copy()
    t = pd.to_datetime(d.ts, unit="ms", utc=True)
    d["hit"] = (d.max_gain >= a.thr).astype(int)
    d["first"] = ((d.max_gain >= a.thr) & (d.worst_pre > -a.thr)).astype(int)
    d["down"] = (d.min_draw <= -a.thr).astype(int)
    d = d.sort_values("ts").reset_index(drop=True)
    half = d.ts.quantile(0.5)
    d["half"] = np.where(d.ts <= half, "H1", "H2")
    cut = pd.Timestamp(half, unit="ms", tz="UTC").strftime("%b %-d, %Y")

    N = len(d)
    base = float(d.hit.mean())
    base_f = float(d["first"].mean())
    base_d = float(d["down"].mean())

    def band(col, lo, hi):
        return (d[col] >= lo) & (d[col] < hi)

    def score(mask, **extra):
        g, o = d[mask], d[~mask]
        n = len(g)
        if n == 0:
            return None
        k = int(g["first"].sum())
        lo, hi = wilson(k, n)
        _, p = ztest(k, n, int(o["first"].sum()), len(o))
        h = {}
        for hh in ("H1", "H2"):
            gg = g[g.half == hh]
            h[hh] = (len(gg), float(gg["first"].mean()) if len(gg) else float("nan"))
        r = {"n": n, "share": n/N, "first": k/n, "flift": (k/n)/base_f,
             "lo": lo, "hi": hi, "p": p,
             "rate": float(g.hit.mean()), "down": float(g["down"].mean()),
             "h1n": h["H1"][0], "h1": h["H1"][1],
             "h2n": h["H2"][0], "h2": h["H2"][1],
             "med_peak": float(g.max_gain.median()),
             "med_end": float(g.end_ret.median()),
             "big": float((g.max_gain >= 0.30).mean()),
             "med_qv": float(g.qv.median())}
        r.update(extra)
        return r

    rows = []
    for cid, fam, label, (l5, h5), (l1, h1_), note in CONFIGS:
        r = score(band("r5", l5, h5) & band("r1", l1, h1_),
                  id=cid, family=fam, label=label,
                  note=note,
                  control=(cid == "D"))
        if r:
            rows.append(r)

    # The correction counts only the nine genuine tests; the production setting
    # is a reference line, not a hypothesis.
    real = [r for r in rows if not r["control"]]
    keep = bh([r["p"] for r in real], q=0.10)
    for r, k in zip(real, keep):
        r["bh"] = bool(k)
        r["agree"] = (r["h1"] > base_f) == (r["h2"] > base_f)
        r["verdict"] = ("keep" if k and r["agree"] and r["flift"] > 1 else
                        "drop" if k and r["agree"] and r["flift"] < 1 else "none")
    for r in rows:
        if r["control"]:
            r["bh"], r["agree"], r["verdict"] = False, True, "none"

    # --- the whole grid, thin cells included and marked as such --------------
    grid = []
    for i, (a5, b5) in enumerate(zip(E[:-1], E[1:])):
        line = []
        for j, (a1, b1) in enumerate(zip(E[:-1], E[1:])):
            r = score(band("r5", a5, b5) & band("r1", a1, b1))
            line.append({"n": 0} if r is None else
                        {"n": r["n"], "first": r["first"], "rate": r["rate"],
                         "down": r["down"], "thin": r["n"] < 150})
        grid.append(line)

    # --- the cold/warm axis on its own --------------------------------------
    ratio = d.r5/d.r1
    edges = [(0, 0.8, "warm · previous bar well above average"),
             (0.8, 1.2, "neutral · previous bar about average"),
             (1.2, 3, "cool · previous bar below average"),
             (3, 10, "cold · previous bar far below average"),
             (10, INF, "dead · previous bar near silent")]
    axis = []
    for lo, hi, nm in edges:
        r = score((ratio >= lo) & (ratio < hi), label=nm,
                  rng=(f"{lo:g}–{hi:g}×" if hi != INF else f"{lo:g}×+"))
        if r:
            axis.append(r)
    ap_ = bh([r["p"] for r in axis], q=0.10)
    for r, k in zip(axis, ap_):
        r["bh"] = bool(k)
        r["agree"] = (r["h1"] > base_f) == (r["h2"] > base_f)
        r["verdict"] = ("keep" if k and r["agree"] and r["flift"] > 1 else
                        "drop" if k and r["agree"] and r["flift"] < 1 else "none")

    # Is there ANY signal in the grid? Eleven cells, one contingency table. If
    # the readings carried information about the target, the cells would not all
    # be drawings from the same rate -- and this is the test of exactly that.
    d["cell"] = (pd.cut(d.r5, E, labels=LAB, right=False).astype(str) + " / "
                 + pd.cut(d.r1, E, labels=LAB, right=False).astype(str))
    tests = {}
    for col in ("first", "down"):
        g = d.groupby("cell").agg(n=(col, "size"), k=(col, "sum"))
        g = g[g.n >= 150]
        chi2, pv, dof, _ = stats.chi2_contingency(
            np.array([g.k.values, (g.n - g.k).values]))
        tests[col] = {"chi2": float(chi2), "p": float(pv), "dof": int(dof),
                      "cells": int(len(g))}
    for col in ("r1", "r5"):
        for out in ("first", "down"):
            sl, _, _, pv, _ = stats.linregress(np.log10(d[col]), d[out])
            tests[f"{col}_{out}"] = {"slope": float(sl), "p": float(pv)}
    lo_ = d[(d.r5 < 100) & (d.r1 < 100)]
    hi_ = d[(d.r5 >= 100) & (d.r1 >= 100)]
    _, pv = ztest(int(lo_["first"].sum()), len(lo_),
                  int(hi_["first"].sum()), len(hi_))
    tests["floor"] = {"lo_n": len(lo_), "lo": float(lo_["first"].mean()),
                      "hi_n": len(hi_), "hi": float(hi_["first"].mean()),
                      "p": float(pv)}

    payload = {"tests": tests, "generated": pd.Timestamp.now(tz="UTC").isoformat(),
               "src": a.src, "thr": a.thr, "min_qv": a.min_qv, "n": N,
               "from": t.min().strftime("%Y-%m-%d"), "to": t.max().strftime("%Y-%m-%d"),
               "days": int(t.dt.strftime("%Y-%m-%d").nunique()),
               "tokens": int(d.symbol.nunique()), "cut": cut,
               "h1n": int((d.half == "H1").sum()), "h2n": int((d.half == "H2").sum()),
               "base": base, "base_first": base_f, "base_down": base_d,
               "med_peak": float(d.max_gain.median()),
               "big": float((d.max_gain >= 0.30).mean()),
               "labels": LAB, "grid": grid, "axis": axis, "configs": rows}
    (OUT_DIR / f"{a.out}.json").write_text(
        json.dumps(payload, default=lambda o: o.item() if hasattr(o, "item") else str(o)))

    print(f"{N:,} spikes >= 50x and >= ${a.min_qv:,.0f} | base +5%-first {base_f:.1%} "
          f"| +5% {base:.1%} | -5% {base_d:.1%}")
    print(f"{'cfg':<4}{'configuration':<30}{'n':>6}{'first':>8}{'lift':>7}"
          f"{'+5%':>7}{'-5%':>7}{'H1':>7}{'H2':>7}  verdict")
    for r in rows:
        print(f"{r['id']:<4}{r['label']:<30}{r['n']:>6,}{r['first']:>8.1%}"
              f"{r['flift']:>7.2f}{r['rate']:>7.1%}{r['down']:>7.1%}"
              f"{r['h1']:>7.1%}{r['h2']:>7.1%}  {r['verdict']}")
    t = tests
    print(f"\nGRID chi2 on +5%-first: {t['first']['chi2']:.1f} "
          f"dof {t['first']['dof']} p={t['first']['p']:.3f}  |  on -5%: "
          f"{t['down']['chi2']:.1f} p={t['down']['p']:.3f}")
    print(f"50-100x both {t['floor']['lo']:.1%} vs >=100x both {t['floor']['hi']:.1%}"
          f"  p={t['floor']['p']:.3f}")
    print("\ncold/warm axis")
    for r in axis:
        print(f"    {r['rng']:<8}{r['label']:<44}{r['n']:>6,}{r['first']:>8.1%}"
              f"{r['flift']:>7.2f}{r['down']:>7.1%}  {r['verdict']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
