#!/usr/bin/env python3
"""Numbers for the page's "+10% accuracy" and "other exchanges" sections."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from vss.config import OUT_DIR                                 # noqa: E402


def wilson(k, n, z=1.96):
    if n == 0:
        return (0.0, 0.0)
    p = k/n
    d = 1 + z*z/n
    c = (p + z*z/(2*n))/d
    h = z*np.sqrt(p*(1-p)/n + z*z/(4*n*n))/d
    return (float(max(0, c-h)), float(min(1, c+h)))


def main() -> int:
    src = sys.argv[1] if len(sys.argv) > 1 else "two_month_cross"
    year_src = sys.argv[2] if len(sys.argv) > 2 else "prespike"
    dst = sys.argv[3] if len(sys.argv) > 3 else "plus10"
    # ---- the year: how accurate can a +10% call get? ----------------------
    P = pd.read_csv(OUT_DIR / f"{year_src}.csv").sort_values("ts").reset_index(drop=True)
    P["y"] = (P.max_gain >= .10).astype(float)
    P["am"] = P.s_cl.abs()
    H1 = P.ts <= P.ts.quantile(.5)
    rules = [
        ("every spike", np.ones(len(P), bool)),
        ("spike move ≥ 5% (either direction)", P.am >= .05),
        ("no spot market + spike move ≥ 5%", (P.has_spot == 0) & (P.am >= .05)),
        ("spike range ≥ 15%", P.s_rng >= .15),
        ("spike move ≥ 10%", P.am >= .10),
        ("no spot + move ≥ 10% + a ≥30% day in the prior month",
         (P.has_spot == 0) & (P.am >= .10) & (P.best_day_30d >= .30)),
    ]
    s = (P.am.rank(pct=True) + P.s_rng.rank(pct=True) + (1 - P.has_spot).rank(pct=True)
         + (-P.n_venues).rank(pct=True) + P.best_day_30d.rank(pct=True))
    for top in (0.05, 0.01, 0.005):
        rules.append((f"top {top:.1%} of a 5-factor score", s >= s.quantile(1 - top)))
    year = []
    for lab, m in rules:
        g = P[m]
        k, n = int(g.y.sum()), len(g)
        lo, hi = wilson(k, n)
        year.append({"label": lab, "n": n, "per_month": n/12, "p": k/n, "lo": lo, "hi": hi,
                     "h1": float(P[m & H1].y.mean()), "h2": float(P[m & ~H1].y.mean()),
                     "down": float((g.min_draw <= -.05).mean()),
                     "med_peak": float(g.max_gain.median())})

    # ---- two months: does the rest of the market change the odds? --------
    D = json.loads((OUT_DIR / f"{src}.json").read_text())
    rows = []
    for d in D["days"]:
        for t in d["tokens"]:
            x = t["xv"]
            rows.append({"date": d["date"], "y": float((t["stats"]["max_gain"] or 0) >= .10),
                         "n_spiked": x["n_spiked"], "n_listed": x["n_listed"],
                         "leader": x["leader"], "bshare": x["binance_share"]})
    R = pd.DataFrame(rows)
    first = R.date < sorted(R.date.unique())[len(R.date.unique())//2]

    def grp(col, order=None, cut=None, labels=None):
        x = pd.cut(R[col], cut, labels=labels) if cut is not None else R[col]
        out = []
        for key, g in R.groupby(x, observed=True):
            if order and key not in order:
                continue
            out.append({"key": str(key), "n": len(g), "p": float(g.y.mean()),
                        "m1": float(R[first & (x == key)].y.mean()) if (first & (x == key)).any() else None,
                        "m2": float(R[~first & (x == key)].y.mean()) if (~first & (x == key)).any() else None})
        return out
    lead_counts = R.leader.fillna("no data").value_counts().to_dict()
    clear = R.leader.isin(["same minute", "binance", "bybit", "okx", "aster"]).sum()
    cross = {"n": len(R), "base": float(R.y.mean()),
             "listed_elsewhere": float((R.n_listed > 1).mean()),
             "spiked_elsewhere": float((R.n_spiked > 1).mean()),
             "lead_counts": lead_counts, "clear_moves": int(clear),
             "by_spiked": grp("n_spiked"), "by_listed": grp("n_listed"),
             "by_share": grp("bshare", cut=[0, .6, .8, .95, 1.01],
                             labels=["under 60%", "60–80%", "80–95%", "95%+"])}
    json.dump({"year": year, "cross": cross,
               "year_n": len(P), "year_base": float(P.y.mean())},
              open(OUT_DIR / f"{dst}.json", "w"))
    for r in year:
        print(f"{r['label']:<55} n {r['n']:>4} ({r['per_month']:.0f}/mo)  +10% {r['p']:.0%} [{r['lo']:.0%}-{r['hi']:.0%}]  halves {r['h1']:.0%}/{r['h2']:.0%}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
