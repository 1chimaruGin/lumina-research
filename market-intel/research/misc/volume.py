#!/usr/bin/env python3
"""
Spike volume as bands, crossed with the ten reading configurations.

    python volume.py --src year50_all

The volume floor is removed entirely here -- 83,000 spikes instead of 8,000 --
because the question needs a band starting at zero, and every page so far has
cut the sample at $300,000 without ever checking what was being thrown away.

The result changes the reading of the previous page. Tested on its own the
configuration looks significant; tested WITHIN each volume band it disappears in
all five. The configurations differ in their volume mix, and it was the volume
speaking. Holding volume fixed is therefore not a refinement of that test, it is
the whole test.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from vss.config import OUT_DIR                                 # noqa: E402
from experiments import wilson, ztest, bh                      # noqa: E402
from configs import CONFIGS, E as RE, LAB as RL                # noqa: E402

INF = float("inf")
VE = [0, 3e5, 8e5, 1e6, 1.5e6, INF]
VL = ["$0–300K", "$300–800K", "$800K–1M", "$1M–1.5M", "$1.5M+"]
# The first band holds nine spikes in ten, and its median bar is under $30,000 --
# so it is split again rather than reported as one thing.
SUB = [(0, 1e4), (1e4, 5e4), (5e4, 1e5), (1e5, 2e5), (2e5, 3e5)]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default="year50_all")
    ap.add_argument("--thr", type=float, default=0.05)
    ap.add_argument("--out", default="volume")
    a = ap.parse_args()

    d = pd.read_csv(OUT_DIR / f"{a.src}.csv")
    d = d[d.max_gain.notna()].copy()
    t = pd.to_datetime(d.ts, unit="ms", utc=True)
    d["first"] = ((d.max_gain >= a.thr) & (d.worst_pre > -a.thr)).astype(int)
    d["hit"] = (d.max_gain >= a.thr).astype(int)
    d["dn"] = (d.min_draw <= -a.thr).astype(int)
    d = d.sort_values("ts").reset_index(drop=True)
    half = d.ts.quantile(0.5)
    d["half"] = np.where(d.ts <= half, "H1", "H2")
    cut = pd.Timestamp(half, unit="ms", tz="UTC").strftime("%b %-d, %Y")

    d["vb"] = pd.cut(d.qv, VE, labels=VL, right=False)
    d["b5"] = pd.cut(d.r5, RE, labels=RL, right=False)
    d["b1"] = pd.cut(d.r1, RE, labels=RL, right=False)
    d["cfg"] = ""
    for cid, _, _, (l5, h5), (l1, h1_), _ in CONFIGS:
        if cid == "D":
            continue
        d.loc[(d.r5 >= l5) & (d.r5 < h5) & (d.r1 >= l1) & (d.r1 < h1_), "cfg"] = cid

    N = len(d)
    base = float(d.hit.mean())
    base_f = float(d["first"].mean())
    base_d = float(d.dn.mean())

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
            h[hh] = float(gg["first"].mean()) if len(gg) else float("nan")
        r = {"n": n, "share": n/N, "first": k/n, "flift": (k/n)/base_f,
             "lo": lo, "hi": hi, "p": p,
             "rate": float(g.hit.mean()), "down": float(g.dn.mean()),
             "edge": float(g.hit.mean() - g.dn.mean()),
             "h1": h["H1"], "h2": h["H2"],
             "med_peak": float(g.max_gain.median()),
             "med_qv": float(g.qv.median()),
             "big": float((g.max_gain >= 0.30).mean())}
        r.update(extra)
        return r

    bands = [score(d.vb == v, label=v) for v in VL]
    keep = bh([r["p"] for r in bands if r], q=0.10)
    for r, k in zip([r for r in bands if r], keep):
        r["bh"] = bool(k)
        r["agree"] = (r["h1"] > base_f) == (r["h2"] > base_f)
        r["verdict"] = ("keep" if k and r["agree"] and r["flift"] > 1 else
                        "drop" if k and r["agree"] and r["flift"] < 1 else "none")

    subs = [score((d.qv >= lo) & (d.qv < hi),
                  label=(f"${lo/1e3:,.0f}K – ${hi/1e3:,.0f}K"))
            for lo, hi in SUB]

    # --- the cross ----------------------------------------------------------
    ids = [c[0] for c in CONFIGS if c[0] != "D"]
    labels = {c[0]: c[2] for c in CONFIGS}
    cross = []
    for cid in ids:
        line = []
        for v in VL:
            r = score((d.cfg == cid) & (d.vb == v))
            line.append({"n": 0} if r is None else
                        {"n": r["n"], "first": r["first"], "thin": r["n"] < 80})
        cross.append({"id": cid, "label": labels[cid], "cells": line,
                      "row": score(d.cfg == cid, label=labels[cid])})

    # --- the confound, stated as a test -------------------------------------
    def chi(frame, col, floor=80):
        g = frame.groupby(col, observed=True).agg(n=("first", "size"),
                                                  k=("first", "sum"))
        g = g[g.n >= floor]
        if len(g) < 2:
            return None
        x, p, dof, _ = stats.chi2_contingency(
            np.array([g.k.values, (g.n - g.k).values]))
        return {"chi2": float(x), "p": float(p), "dof": int(dof),
                "cells": int(len(g)), "lo": float((g.k/g.n).min()),
                "hi": float((g.k/g.n).max())}

    c = d[d.cfg != ""]
    tests = {"volume": chi(c, "vb"), "config": chi(c, "cfg"),
             "within": {v: chi(c[c.vb == v], "cfg") for v in VL}}
    for col, out in (("qv", "first"), ("qv", "dn")):
        sl, _, _, pv, _ = stats.linregress(np.log10(d[col].clip(lower=1)), d[out])
        tests[f"trend_{out}"] = {"slope": float(sl), "p": float(pv)}

    payload = {"generated": pd.Timestamp.now(tz="UTC").isoformat(),
               "src": a.src, "thr": a.thr, "n": N,
               "from": t.min().strftime("%Y-%m-%d"), "to": t.max().strftime("%Y-%m-%d"),
               "days": int(t.dt.strftime("%Y-%m-%d").nunique()),
               "tokens": int(d.symbol.nunique()), "cut": cut,
               "h1n": int((d.half == "H1").sum()), "h2n": int((d.half == "H2").sum()),
               "base": base, "base_first": base_f, "base_down": base_d,
               "med_peak": float(d.max_gain.median()),
               "vl": VL, "bands": bands, "subs": subs, "cross": cross,
               "ids": ids, "tests": tests}
    (OUT_DIR / f"{a.out}.json").write_text(
        json.dumps(payload, default=lambda o: o.item() if hasattr(o, "item") else str(o)))

    print(f"{N:,} spikes, no volume floor | base +5%-first {base_f:.1%} "
          f"| +5% {base:.1%} | -5% {base_d:.1%}\n")
    print(f"{'band':<12}{'n':>8}{'first':>8}{'lift':>7}{'+5%':>7}{'-5%':>7}"
          f"{'edge':>7}{'H1':>7}{'H2':>7}  verdict")
    for r in bands:
        print(f"{r['label']:<12}{r['n']:>8,}{r['first']:>8.1%}{r['flift']:>7.2f}"
              f"{r['rate']:>7.1%}{r['down']:>7.1%}{r['edge']:>+7.1%}"
              f"{r['h1']:>7.1%}{r['h2']:>7.1%}  {r['verdict']}")
    print(f"\ninside $0–300K ({bands[0]['share']:.0%} of everything, "
          f"median bar ${bands[0]['med_qv']:,.0f}):")
    for r in subs:
        print(f"  {r['label']:<18}{r['n']:>8,}{r['first']:>8.1%}{r['flift']:>7.2f}")
    T = tests
    print(f"\nvolume        chi2={T['volume']['chi2']:7.1f} dof={T['volume']['dof']}"
          f" p={T['volume']['p']:.2e}")
    print(f"config alone  chi2={T['config']['chi2']:7.1f} dof={T['config']['dof']}"
          f" p={T['config']['p']:.2e}")
    for v, r in T["within"].items():
        if r:
            print(f"  within {v:<11} chi2={r['chi2']:6.2f} dof={r['dof']:2d} "
                  f"p={r['p']:.3f}  range {r['lo']:.1%}–{r['hi']:.1%}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
