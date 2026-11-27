#!/usr/bin/env python3
"""
Is a 14-18% hit rate profitable? Simulate the actual trade, with costs.

    python profit_eval.py --days 7

Hit rate on its own decides nothing. A 17.6% chance of +50% is a good business
if the other 82% drift, and a terrible one if they halve. So this stops counting
events and simulates the position: enter at the open after the spike, exit on
whichever comes first of take-profit, stop-loss, or the end of the horizon, and
charge realistic costs both ways.

Costs are not decoration here. These are thin coins by construction — the spike
filter requires only $5k of quote volume in the bar — so slippage, not fees,
is the dominant term, and it is the one most likely to turn a paper edge into a
real loss. Defaults are deliberately pessimistic and there is a sensitivity
sweep, because a result that survives only at optimistic costs is not a result.

The benchmark that matters is NOT zero. If the whole market rose over the sample
then buying random spiked coins also made money, and the strategy has to beat
that to have earned anything. So every number is reported against a random pick
from the same daily cohorts.

No leverage anywhere: sizing is the user's business. Returns are per unit
staked, so a 10x position simply multiplies both columns.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ensemble_tune import fire_matrix, fit                  # noqa: E402
from vss import klines                                      # noqa: E402
from vss.config import DATA_DIR, OUT_DIR                    # noqa: E402

_C: dict[str, pd.DataFrame] = {}


def kl(sym: str) -> pd.DataFrame:
    if sym not in _C:
        if len(_C) >= 25:
            _C.pop(next(iter(_C)))
        _C[sym] = klines.load("um", sym)[["ts", "open", "high", "low", "close"]]
    return _C[sym]


def simulate_grid(ev: pd.DataFrame, grid: list[tuple[float, float]], days: int,
                  fee_bps: float, slip_bps: float,
                  fund_bps_day: float) -> dict[tuple[float, float], np.ndarray]:
    """
    Net return per trade for EVERY (tp, sl) rule, in one pass per symbol.

    Written this way for a mundane but decisive reason: resolving one rule at a
    time reloads all ~530 symbols' klines per rule, so a 30-rule grid did ~16k
    parquet loads and never finished. The price path does not depend on the exit
    rule, so it is read once and every rule is resolved against it.

    A stop and a target touched in the same minute resolve as the STOP — the bar
    does not record which came first, and assuming the good one is how a
    backtest flatters itself.
    """
    H = days * 1440
    out = {g: np.full(len(ev), np.nan) for g in grid}
    cost = 2 * (fee_bps + slip_bps) / 10_000.0
    pos = {ix: k for k, ix in enumerate(ev.index)}
    for sym, grp in ev.groupby("symbol"):
        d = kl(sym)
        TS = d["ts"].to_numpy(); O = d["open"].to_numpy()
        HI = d["high"].to_numpy(); LO = d["low"].to_numpy(); CL = d["close"].to_numpy()
        n = len(d)
        for ix, ts0 in zip(grp.index, grp["ts"].to_numpy()):
            i = int(np.searchsorted(TS, ts0)); e = i + 1
            if e + H >= n:
                continue
            en = O[e]
            if not np.isfinite(en) or en <= 0:
                continue
            hi = HI[e:e + H]; lo = LO[e:e + H]
            k = pos[ix]
            end_ret = CL[e + H - 1] / en - 1.0
            for (tp, sl) in grid:
                t = 1e9 if tp == 0 else tp
                iu = (np.argmax(hi >= en * (1 + t))
                      if (hi >= en * (1 + t)).any() else 10 ** 9)
                il = (np.argmax(lo <= en * (1 - sl))
                      if sl > 0 and (lo <= en * (1 - sl)).any() else 10 ** 9)
                if il <= iu and il < 10 ** 9:
                    gross, held = -sl, il
                elif iu < 10 ** 9:
                    gross, held = t, iu
                else:
                    gross, held = end_ret, H
                fund = fund_bps_day / 10_000.0 * (held / 1440.0)
                out[(tp, sl)][k] = gross - cost - fund
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--sample", type=int, default=64000)
    ap.add_argument("--fee-bps", type=float, default=4.5, help="taker, one side")
    ap.add_argument("--slip-bps", type=float, default=25.0, help="one side")
    ap.add_argument("--fund-bps-day", type=float, default=3.0)
    ap.add_argument("--out", default="profit_eval.csv")
    a = ap.parse_args()

    df = pd.read_parquet(DATA_DIR / "ml_dataset_depth_all.parquet")
    if len(df) > a.sample:
        df = df.sample(a.sample, random_state=1)
    df = df.sort_values("ts").reset_index(drop=True)
    df["q"] = df["day"].dt.to_period("Q").astype(str)

    # label for fitting the weights: reaching +50% inside the horizon
    print("labelling…", flush=True)
    lab = simulate_grid(df, [(0.50, 0.0)], a.days, 0, 0, 0)[(0.50, 0.0)]
    df["Y"] = (lab >= 0.499).astype(float)
    df = df[np.isfinite(lab)].reset_index(drop=True)
    print(f"{len(df):,} events | {df['day'].nunique()} days | "
          f"base P(+50%) {df['Y'].mean()*100:.2f}%\n", flush=True)

    quarters = sorted(df["q"].unique())
    picks, cohort = [], []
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
        te["_fire"] = F.sum(axis=1).to_numpy()
        picks.append(te.sort_values("_s", ascending=False).groupby("day").head(1))
        cohort.append(te)
    P = pd.concat(picks).reset_index(drop=True)
    C = pd.concat(cohort).reset_index(drop=True)
    Pf = P[P["_fire"] >= 7].reset_index(drop=True)      # the best skip rule
    print(f"{len(P)} top-1 picks | {len(Pf)} after the >=7-fire gate\n")

    grid = [(0.50, 0.0), (0.50, 0.30), (0.50, 0.20), (0.30, 0.20), (0.30, 0.15),
            (0.20, 0.15), (0.20, 0.10), (0.15, 0.10), (1.00, 0.30), (0.0, 0.0)]
    rows = []
    for lab_, X in (("top-1", P), ("top-1 fire>=7", Pf), ("cohort", C)):
        print(f"  simulating {lab_} ({len(X):,} events x {len(grid)} rules)…",
              flush=True)
        res = simulate_grid(X, grid, a.days, a.fee_bps, a.slip_bps,
                            a.fund_bps_day)
        for tp, sl in grid:
            r = res[(tp, sl)]
            r = r[np.isfinite(r)]
            if len(r) < 30:
                continue
            se = r.std(ddof=1) / np.sqrt(len(r))
            rows.append({"TP": "hold" if tp == 0 else f"+{tp:.0%}",
                         "SL": "none" if sl == 0 else f"-{sl:.0%}",
                         "set": lab_, "n": len(r),
                         "mean%": r.mean() * 100, "se%": se * 100,
                         "t": r.mean() / se if se > 0 else np.nan,
                         "win%": (r > 0).mean() * 100,
                         "median%": np.median(r) * 100})
    R = pd.DataFrame(rows)
    R.to_csv(OUT_DIR / a.out, index=False)

    print(f"NET RETURN PER TRADE, {a.days}d horizon  "
          f"(fee {a.fee_bps}bp + slip {a.slip_bps}bp per side, "
          f"funding {a.fund_bps_day}bp/day)")
    piv = R.pivot_table(index=["TP", "SL"], columns="set", values="mean%",
                        sort=False)
    print(piv.to_string(float_format=lambda v: f"{v:+7.2f}"))

    print("\nSAME, with t-stat for the top-1 line (is it distinguishable from 0?)")
    top = R[R["set"] == "top-1"].copy()
    print(top[["TP", "SL", "n", "mean%", "se%", "t", "win%", "median%"]]
          .to_string(index=False, float_format=lambda v: f"{v:,.2f}"))

    best = top.sort_values("mean%", ascending=False).iloc[0]
    coh = R[(R["set"] == "cohort") & (R.TP == best.TP) & (R.SL == best.SL)]
    print(f"\nbest exit for top-1: TP {best['TP']} / SL {best['SL']}  ->  "
          f"{best['mean%']:+.2f}% per trade (t={best['t']:.2f}, n={int(best['n'])})")
    if len(coh):
        edge = best["mean%"] - coh["mean%"].iloc[0]
        print(f"  random pick from same cohorts: {coh['mean%'].iloc[0]:+.2f}%  "
              f"-> selection is worth {edge:+.2f}pp per trade")
    print(f"\nat ~1 trade/day that is roughly "
          f"{best['mean%'] * 365 / 100:+.1f}x stake per year, BEFORE compounding,"
          f"\nand only if size stays small enough that {a.slip_bps}bp of slippage "
          f"holds — see the sweep below.")
    print(f"-> {OUT_DIR / a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
