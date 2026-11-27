#!/usr/bin/env python3
"""
What do the WRONG picks actually do?

    python failure_profile.py --barrier 0.20 --days 14 --top-k 3

"45% hit rate" means 55% of picks are wrong, but that number hides the thing
that decides whether the system is usable. A miss is one of two very different
events:

    DUMP   the down barrier was hit first — a real loss, and on 10x leverage a
           -20% move is the whole account
    FLAT   neither barrier was touched inside the horizon — the trade simply
           never happened, costing time and funding, not capital

A selector that turns misses from DUMP into FLAT is worth a lot even if its hit
rate does not move at all, and no accuracy number can show that. So this splits
every pick three ways and also reports the excursions — how far the position ran
in favour (MFE) and against (MAE) before resolving — because those govern what a
stop actually does to the distribution.

Walk-forward by quarter, NB weights fitted on strictly earlier data, picks taken
top-K per day exactly as the live picker selects them.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ensemble_tune import CONDITIONS, fire_matrix, fit, kl   # noqa: E402
from vss.config import DATA_DIR, OUT_DIR                     # noqa: E402


def resolve(ev: pd.DataFrame, barrier: float, days: int) -> pd.DataFrame:
    """Outcome class plus excursions for every event."""
    H = days * 1440
    n = len(ev)
    cls = np.full(n, "", dtype=object)
    mfe = np.full(n, np.nan); mae = np.full(n, np.nan)
    endret = np.full(n, np.nan)
    pos = {ix: k for k, ix in enumerate(ev.index)}
    for sym, grp in ev.groupby("symbol"):
        d = kl(sym)
        TS = d["ts"].to_numpy(); O = d["open"].to_numpy()
        HI = d["high"].to_numpy(); LO = d["low"].to_numpy()
        for ix, ts0 in zip(grp.index, grp["ts"].to_numpy()):
            i = int(np.searchsorted(TS, ts0)); e = i + 1
            if e + H >= len(d):
                continue
            en = O[e]
            if not np.isfinite(en) or en <= 0:
                continue
            hi = HI[e:e + H]; lo = LO[e:e + H]
            k = pos[ix]
            up, dn = en * (1 + barrier), en * (1 - barrier)
            iu = np.argmax(hi >= up) if (hi >= up).any() else 10 ** 9
            il = np.argmax(lo <= dn) if (lo <= dn).any() else 10 ** 9
            if iu < il:
                cls[k] = "WIN"
            elif il < iu:
                cls[k] = "DUMP"
            else:
                cls[k] = "FLAT"
            mfe[k] = hi.max() / en - 1.0
            mae[k] = lo.min() / en - 1.0
            endret[k] = O[min(e + H, len(O) - 1)] / en - 1.0
    ev = ev.copy()
    ev["cls"] = cls; ev["mfe"] = mfe; ev["mae"] = mae; ev["endret"] = endret
    return ev[ev["cls"] != ""]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--barrier", type=float, default=0.20)
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--sample", type=int, default=25000)
    ap.add_argument("--top-k", type=int, default=3)
    ap.add_argument("--out", default="failure_profile.csv")
    a = ap.parse_args()

    df = pd.read_parquet(DATA_DIR / "ml_dataset_depth_all.parquet")
    if len(df) > a.sample:
        df = df.sample(a.sample, random_state=1)
    df = df.sort_values("ts").reset_index(drop=True)
    print(f"{len(df):,} spike-days | +/-{a.barrier:.0%} / {a.days}d", flush=True)

    df = resolve(df, a.barrier, a.days).reset_index(drop=True)
    df["Y"] = (df["cls"] == "WIN").astype(float)
    y = df["Y"].to_numpy()
    print(f"{len(df):,} resolved | base WIN {y.mean()*100:.2f}%\n", flush=True)

    df["q"] = df["day"].dt.to_period("Q").astype(str)
    quarters = sorted(df["q"].unique())
    picks = []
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
        picks.append(te.sort_values("_s", ascending=False)
                       .groupby("day").head(a.top_k))
    P = pd.concat(picks).reset_index(drop=True)
    P.to_csv(OUT_DIR / a.out, index=False)

    def profile(x: pd.DataFrame, label: str) -> dict:
        n = len(x)
        c = x["cls"].value_counts()
        return {"set": label, "n": n,
                "WIN%": 100 * c.get("WIN", 0) / n,
                "DUMP%": 100 * c.get("DUMP", 0) / n,
                "FLAT%": 100 * c.get("FLAT", 0) / n,
                "med_MFE%": 100 * x["mfe"].median(),
                "med_MAE%": 100 * x["mae"].median(),
                "mean_end%": 100 * x["endret"].mean(),
                "med_end%": 100 * x["endret"].median()}

    rows = [profile(df[df["q"] >= quarters[2]], "ALL spikes (baseline)"),
            profile(P, f"NB top-{a.top_k} picks")]
    R = pd.DataFrame(rows)
    print("OUTCOME DECOMPOSITION")
    print(R.to_string(index=False, float_format=lambda v: f"{v:,.2f}"))

    b = rows[0]; p = rows[1]
    print(f"\nFALSE POSITIVES: {100 - p['WIN%']:.1f}% of picks are wrong")
    print(f"  of those, {p['DUMP%']:.1f}pp DUMP (hit -{a.barrier:.0%} first) "
          f"and {p['FLAT%']:.1f}pp go FLAT (never resolve)")
    print(f"\nvs picking at random from the same cohorts:")
    print(f"  DUMP {b['DUMP%']:.1f}% -> {p['DUMP%']:.1f}%  "
          f"({p['DUMP%'] - b['DUMP%']:+.1f}pp)")
    print(f"  FLAT {b['FLAT%']:.1f}% -> {p['FLAT%']:.1f}%  "
          f"({p['FLAT%'] - b['FLAT%']:+.1f}pp)")
    print(f"  WIN  {b['WIN%']:.1f}% -> {p['WIN%']:.1f}%  "
          f"({p['WIN%'] - b['WIN%']:+.1f}pp)")

    wr = p["WIN%"] / max(p["WIN%"] + p["DUMP%"], 1e-9) * 100
    bwr = b["WIN%"] / max(b["WIN%"] + b["DUMP%"], 1e-9) * 100
    print(f"\namong picks that RESOLVE (ignoring FLAT): "
          f"{wr:.1f}% win vs {bwr:.1f}% baseline")
    print(f"-> {OUT_DIR / a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
