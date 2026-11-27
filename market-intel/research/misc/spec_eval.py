#!/usr/bin/env python3
"""
The spec, measured exactly as stated: does the coin's PRICE reach +50%?

    python spec_eval.py --pump 0.50 --days 7

Leverage is the user's business, so no liquidation barrier and no account
arithmetic appears here. The question is only:

    of the coins that super-spiked, which ones go on to gain >= +50%
    within a week, and can the selector name them?

Two things are reported side by side, because on their own each one misleads:

  TOUCH   P(high reaches +50% at any point in the window). This is the literal
          spec, and it is also the metric that flatters a volatility selector —
          a coin that swings violently touches +50% without ever being a coin
          you would have wanted to hold.
  HOLD    P(+50% is reached AND the price has not first fallen -30%). Same
          event, minus the ones that gutted you on the way. The gap between
          TOUCH and HOLD is the part of the headline number that is not real.

Failures are split into DUMP (fell -30% or worse) and FLAT (neither), because
"named a coin that went nowhere" and "named a coin that collapsed" are not the
same failure and the user has been explicit that the second is unacceptable.

Walk-forward by quarter; NB weights fitted on strictly earlier data.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ensemble_tune import fire_matrix, fit, kl              # noqa: E402
from vss.config import DATA_DIR, OUT_DIR                    # noqa: E402


def evaluate(ev: pd.DataFrame, pump: float, dump: float,
             horizons: list[int]) -> pd.DataFrame:
    """Per event: did it touch +pump, and did it dump first, at each horizon."""
    maxH = max(horizons) * 1440
    n = len(ev)
    cols = {f"touch_{h}": np.full(n, np.nan) for h in horizons}
    cols.update({f"hold_{h}": np.full(n, np.nan) for h in horizons})
    cols.update({f"dump_{h}": np.full(n, np.nan) for h in horizons})
    cols.update({f"peak_{h}": np.full(n, np.nan) for h in horizons})
    pos = {ix: k for k, ix in enumerate(ev.index)}
    for sym, grp in ev.groupby("symbol"):
        d = kl(sym)
        TS = d["ts"].to_numpy(); O = d["open"].to_numpy()
        HI = d["high"].to_numpy(); LO = d["low"].to_numpy()
        for ix, ts0 in zip(grp.index, grp["ts"].to_numpy()):
            i = int(np.searchsorted(TS, ts0)); e = i + 1
            if e + maxH >= len(d):
                continue
            en = O[e]
            if not np.isfinite(en) or en <= 0:
                continue
            k = pos[ix]
            for h in horizons:
                H = h * 1440
                hi = HI[e:e + H]; lo = LO[e:e + H]
                up, dn = en * (1 + pump), en * (1 - dump)
                iu = np.argmax(hi >= up) if (hi >= up).any() else 10 ** 9
                il = np.argmax(lo <= dn) if (lo <= dn).any() else 10 ** 9
                cols[f"touch_{h}"][k] = 1.0 if iu < 10 ** 9 else 0.0
                cols[f"hold_{h}"][k] = 1.0 if iu < il else 0.0
                cols[f"dump_{h}"][k] = 1.0 if il < 10 ** 9 else 0.0
                cols[f"peak_{h}"][k] = hi.max() / en - 1.0
    out = ev.copy()
    for c, v in cols.items():
        out[c] = v
    return out.dropna(subset=[f"touch_{horizons[0]}"])


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pump", type=float, default=0.50, help="pump threshold")
    ap.add_argument("--dump", type=float, default=0.30, help="what counts as dumping")
    ap.add_argument("--days", type=int, default=7, help="primary horizon")
    ap.add_argument("--horizons", default="1,3,7,14")
    ap.add_argument("--sample", type=int, default=25000)
    ap.add_argument("--out", default="spec_eval.csv")
    a = ap.parse_args()

    H = [int(x) for x in a.horizons.split(",")]
    df = pd.read_parquet(DATA_DIR / "ml_dataset_depth_all.parquet")
    if len(df) > a.sample:
        df = df.sample(a.sample, random_state=1)
    df = df.sort_values("ts").reset_index(drop=True)
    print(f"{len(df):,} spike events | pump >= +{a.pump:.0%} "
          f"({1+a.pump:.2f}x) | dump = -{a.dump:.0%}\n", flush=True)

    df = evaluate(df, a.pump, a.dump, H).reset_index(drop=True)
    print(f"{len(df):,} events with full forward data\n", flush=True)

    # fit target = the spec itself at the primary horizon
    df["Y"] = df[f"hold_{a.days}"]
    df["q"] = df["day"].dt.to_period("Q").astype(str)
    quarters = sorted(df["q"].unique())

    picks3, picks1, cohorts = [], [], []
    for i, q in enumerate(quarters):
        if i < 2:
            continue
        tr, te = df[df["q"] < q], df[df["q"] == q].copy()
        if len(tr) < 3000 or len(te) < 300:
            continue
        cuts, wts, size = fit(tr, tr["Y"].to_numpy(), [0.20], tune=False)
        F = fire_matrix(te, cuts)
        w = np.array([wts.get(c, 0.0) / size.get(c, 1.0) for c in F.columns])
        te["_s"] = F.to_numpy().astype(float) @ w
        srt = te.sort_values("_s", ascending=False)
        picks3.append(srt.groupby("day").head(3))
        picks1.append(srt.groupby("day").head(1))
        cohorts.append(te)
    C = pd.concat(cohorts); P3 = pd.concat(picks3); P1 = pd.concat(picks1)
    P3.to_csv(OUT_DIR / a.out, index=False)

    print(f"P(price reaches +{a.pump:.0%} = {1+a.pump:.2f}x) — TOUCH")
    rows = []
    for h in H:
        rows.append({"horizon": f"{h}d",
                     "cohort%": C[f"touch_{h}"].mean() * 100,
                     "NB top-3%": P3[f"touch_{h}"].mean() * 100,
                     "NB top-1%": P1[f"touch_{h}"].mean() * 100})
    T = pd.DataFrame(rows)
    T["lift_top3"] = T["NB top-3%"] / T["cohort%"]
    print(T.to_string(index=False, float_format=lambda v: f"{v:6.2f}"))

    print(f"\nsame event, minus those that first fell -{a.dump:.0%} — HOLD")
    rows = []
    for h in H:
        rows.append({"horizon": f"{h}d",
                     "cohort%": C[f"hold_{h}"].mean() * 100,
                     "NB top-3%": P3[f"hold_{h}"].mean() * 100,
                     "NB top-1%": P1[f"hold_{h}"].mean() * 100})
    Hd = pd.DataFrame(rows)
    Hd["lift_top3"] = Hd["NB top-3%"] / Hd["cohort%"]
    print(Hd.to_string(index=False, float_format=lambda v: f"{v:6.2f}"))

    d = a.days
    print(f"\nFAILURE SPLIT at {d}d (top-3 picks vs cohort)")
    for lab, x in (("cohort", C), ("NB top-3", P3), ("NB top-1", P1)):
        t = x[f"touch_{d}"].mean() * 100
        dm = x[(x[f"touch_{d}"] == 0)][f"dump_{d}"].mean() * 100
        n = len(x)
        print(f"  {lab:<9} n={n:>6}  pumped {t:5.2f}%  |  of the {100-t:5.2f}% "
              f"that did not, {dm:5.1f}% fell -{a.dump:.0%} or worse")

    print(f"\nmedian peak gain within {d}d")
    for lab, x in (("cohort", C), ("NB top-3", P3), ("NB top-1", P1)):
        p = x[f"peak_{d}"]
        print(f"  {lab:<9} median {p.median()*100:6.2f}%  "
              f"({1+p.median():.2f}x)   90th pct {p.quantile(0.9)*100:7.2f}%")

    best = P1[f"touch_{d}"].mean() * 100
    print(f"\nAGAINST THE 90% BAR: top-1 pick reaches +{a.pump:.0%} within {d}d "
          f"{best:.1f}% of the time")
    print(f"  needed lift for 90%: "
          f"{9 * (1 - C[f'touch_{d}'].mean()) / max(C[f'touch_{d}'].mean(), 1e-9):.1f}x"
          f"  |  achieved: {best / max(C[f'touch_{d}'].mean()*100, 1e-9):.2f}x")
    print(f"-> {OUT_DIR / a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
