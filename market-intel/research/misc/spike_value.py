#!/usr/bin/env python3
"""
Is the volume spike itself informative, or just a filter we never questioned?

    python spike_value.py --pump 0.50 --days 7

Every experiment in this repo starts from a spike. That makes the spike an
untested axiom: we have measured which SPIKED coins pump, never whether spiked
coins pump more than unspiked ones. If a random coin-day pumps at the same rate,
the whole detector is decoration and the real work is being done by the
features layered on top of it.

The comparison has to be matched, because spiked coins are not a random sample —
they are smaller, thinner and more volatile, and all three raise the odds of any
large move. So alongside the raw comparison this matches each spike-day to
control coin-days on the SAME calendar day with similar size and volatility, so
that the only systematic difference left is the spike.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from vss import klines                                        # noqa: E402
from vss.config import DATA_DIR, OUT_DIR                      # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pump", type=float, default=0.50)
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--t1", type=float, default=50.0)
    ap.add_argument("--t5", type=float, default=150.0)
    ap.add_argument("--ma-n", type=int, default=10)
    ap.add_argument("--min-qv", type=float, default=5_000.0)
    ap.add_argument("--symbols", type=int, default=180)
    a = ap.parse_args()

    syms = klines.stored_symbols("um")[:a.symbols]
    H = a.days * 1440
    rows = []
    for n, sym in enumerate(syms):
        try:
            d = klines.load("um", sym)
        except Exception:                                      # noqa: BLE001
            continue
        if len(d) < 40 * 1440:
            continue
        v = d["volume"].astype(float).to_numpy()
        qv = d["quote_volume"].astype(float).to_numpy()
        O = d["open"].to_numpy(); HI = d["high"].to_numpy()
        C = d["close"].to_numpy()
        ts = d["ts"].to_numpy()
        prev = np.roll(v, 1); prev[0] = np.nan
        ma = pd.Series(v).shift(1).rolling(a.ma_n, min_periods=a.ma_n).mean().to_numpy()
        with np.errstate(divide="ignore", invalid="ignore"):
            r5 = v / np.where(prev > 0, prev, np.nan)
            r1 = v / np.where(ma > 0, ma, np.nan)
        spike = (r5 >= a.t5) & (r1 >= a.t1) & (qv >= a.min_qv)
        spike = np.nan_to_num(spike, nan=0).astype(bool)

        # size / vol context, all from the past
        rvol = pd.Series(np.log(C / np.roll(C, 1))).rolling(
            1440, min_periods=240).std().shift(1).to_numpy()
        base_qv = pd.Series(qv).shift(1).rolling(1440, min_periods=240).mean().to_numpy()

        # sample one candidate bar per coin-day: the day's max ma_ratio bar
        day = (ts // 86_400_000)
        df = pd.DataFrame({"day": day, "i": np.arange(len(d)), "r1": r1,
                           "spike": spike})
        idx = df.groupby("day")["r1"].idxmax().dropna().astype(int).to_numpy()
        for i in idx:
            if i + 1 + H >= len(d) or i < 2 * 1440:
                continue
            en = O[i + 1]
            if not np.isfinite(en) or en <= 0:
                continue
            y = 1.0 if (HI[i + 1:i + 1 + H] >= en * (1 + a.pump)).any() else 0.0
            rows.append({"symbol": sym, "day": int(day[i]),
                         "spiked": bool(df.at[i, "spike"]),
                         "rvol": rvol[i], "base_qv": base_qv[i], "Y": y})
        if (n + 1) % 30 == 0:
            print(f"  {n+1}/{len(syms)} symbols, {len(rows):,} coin-days",
                  flush=True)

    D = pd.DataFrame(rows).dropna(subset=["rvol", "base_qv"])
    D.to_csv(OUT_DIR / "spike_value.csv", index=False)
    sp, ns = D[D.spiked], D[~D.spiked]
    print(f"\n{len(D):,} coin-days | {int(D.spiked.sum()):,} with a spike "
          f"({100*D.spiked.mean():.2f}%)\n")
    print(f"RAW: P(+{a.pump:.0%} within {a.days}d)")
    print(f"  spiked      {sp.Y.mean()*100:6.2f}%   n={len(sp):,}")
    print(f"  not spiked  {ns.Y.mean()*100:6.2f}%   n={len(ns):,}")
    print(f"  lift        {sp.Y.mean()/max(ns.Y.mean(),1e-9):6.2f}x")

    # matched: same day, similar size and volatility
    D["qb"] = pd.qcut(D["base_qv"].rank(method="first"), 5, labels=False)
    D["vb"] = pd.qcut(D["rvol"].rank(method="first"), 5, labels=False)
    g = D.groupby(["day", "qb", "vb"])
    keep = g.filter(lambda x: x["spiked"].any() and (~x["spiked"]).any())
    if len(keep):
        m = keep.groupby(["day", "qb", "vb", "spiked"])["Y"].mean().unstack()
        m = m.dropna()
        print(f"\nMATCHED on (calendar day, size quintile, volatility quintile)")
        print(f"  {len(m):,} matched strata")
        print(f"  spiked      {m[True].mean()*100:6.2f}%")
        print(f"  not spiked  {m[False].mean()*100:6.2f}%")
        diff = m[True] - m[False]
        se = diff.std(ddof=1) / np.sqrt(len(diff))
        print(f"  difference  {diff.mean()*100:+6.2f}pp  "
              f"(t={diff.mean()/se:.2f})")
        if diff.mean() - 1.96 * se > 0:
            print("  -> the spike ADDS information beyond size and volatility")
        else:
            print("  -> the spike adds NOTHING once size and volatility "
                  "are matched")
    print(f"-> {OUT_DIR / 'spike_value.csv'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
