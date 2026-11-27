#!/usr/bin/env python3
"""
Does any feature predict DIRECTION, or only movement?

    python direction_test.py --barrier 0.20 --days 7
    python direction_test.py --barrier 0.30 --days 7 --with-oi

This is the test that should have existed from the start, and its absence is
why this project spent so long on a signal that did not do what it appeared to.

The trap: ranking by "P(reaches +50%)" rewards VOLATILITY, not direction. A coin
that moves a lot will reach +50% more often than a quiet one — and it will also
reach -50% more often. Optimise that metric and you select movement, then
mistake it for a pump signal. Measured that way the old score looked 3x better
than random at finding pumps; it was also 2.3x better at finding dumps.

The fix is a SYMMETRIC barrier race: from the entry price, does +X% get touched
before -X%? Both barriers are the same distance, so volatility cancels out and
only directional bias survives. 50% means no edge whatsoever.

Read the output as: "up_first %" against "random up_first %" on the same days.
A feature only has directional information if it beats its own random control.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from vss import klines                                    # noqa: E402
from vss.config import OUT_DIR                            # noqa: E402

_C: dict[str, pd.DataFrame] = {}


def kl(sym: str) -> pd.DataFrame:
    if sym not in _C:
        if len(_C) >= 25:
            _C.pop(next(iter(_C)))
        _C[sym] = klines.load("um", sym)[["ts", "open", "high", "low"]]
    return _C[sym]


def race(df: pd.DataFrame, barrier: float, days: int) -> tuple[int, int, int]:
    """(+X% first, -X% first, neither) — same distance both ways."""
    H = days * 1440
    up = dn = none = 0
    for sym, grp in df.groupby("symbol"):
        d = kl(sym)
        TS = d["ts"].to_numpy(); O = d["open"].to_numpy()
        HI = d["high"].to_numpy(); LO = d["low"].to_numpy()
        for ts0 in grp["ts"].to_numpy():
            i = int(np.searchsorted(TS, ts0)); e = i + 1
            if e + H >= len(d):
                continue
            en = O[e]
            if not np.isfinite(en) or en <= 0:
                continue
            hi = HI[e:e + H]; lo = LO[e:e + H]
            iu = np.argmax(hi >= en * (1 + barrier)) if (hi >= en * (1 + barrier)).any() else 10 ** 9
            il = np.argmax(lo <= en * (1 - barrier)) if (lo <= en * (1 - barrier)).any() else 10 ** 9
            if iu < il:
                up += 1
            elif il < 10 ** 9:
                dn += 1
            else:
                none += 1
    return up, dn, none


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--barrier", type=float, default=0.20)
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--top-k", type=int, default=3)
    ap.add_argument("--with-oi", action="store_true",
                    help="also test positioning features from oi_study.csv")
    ap.add_argument("--seeds", type=int, default=3)
    args = ap.parse_args()

    ev = pd.read_csv("out/daily_cohorts.csv", parse_dates=["day"])
    feats = ["ma_ratio", "prev_ratio", "spike_qv", "day_qv", "base_qv",
             "n_spikes_day", "ret_day", "ret_prior_7d", "drawdown_30d",
             "range_pos_30d", "rvol_1d", "taker_buy_share", "age_days",
             "mcap_proxy"]
    if args.with_oi and (OUT_DIR / "oi_study.csv").exists():
        oi = pd.read_csv(OUT_DIR / "oi_study.csv")
        cols = [c for c in ("oi_usd", "global_acct_ratio", "crowd_gap",
                            "top_pos_ratio", "oi_chg_4h", "oi_chg_24h",
                            "taker_ratio") if c in oi.columns]
        ev = ev.merge(oi[["symbol", "ts"] + cols], on=["symbol", "ts"], how="inner")
        feats += cols
    feats = [f for f in feats if f in ev.columns]

    print(f"{len(ev):,} spike-days | +/-{args.barrier:.0%} barrier | "
          f"{args.days}d | top-{args.top_k} of each day")
    print("50% = no directional edge. only beating the RANDOM column matters.\n")

    days = [g for _, g in ev.groupby("day")]
    days = [g for g in days if len(g) >= args.top_k + 1]

    # random control on the same days
    rnd_rates = []
    for s in range(args.seeds):
        rp = pd.concat([g.sample(args.top_k, random_state=s * 97 + 13) for g in days])
        u, d, _ = race(rp, args.barrier, args.days)
        if u + d:
            rnd_rates.append(100 * u / (u + d))
    base = float(np.mean(rnd_rates)) if rnd_rates else np.nan
    print(f"RANDOM control: {base:.1f}% up-first "
          f"(seeds: {', '.join(f'{r:.1f}' for r in rnd_rates)})\n")

    rows = []
    for f in feats:
        for hi in (True, False):
            picks = []
            for g in days:
                gg = g.dropna(subset=[f])
                if len(gg) < args.top_k + 1:
                    continue
                r = gg[f].rank(pct=True)
                picks.append(gg.loc[(r.nlargest if hi else r.nsmallest)(args.top_k).index])
            if not picks:
                continue
            u, d, n = race(pd.concat(picks), args.barrier, args.days)
            if u + d < 80:
                continue
            rate = 100 * u / (u + d)
            rows.append({"feature": f, "take": "high" if hi else "low",
                         "decided": u + d, "up_first%": rate,
                         "vs_random_pp": rate - base})

    res = pd.DataFrame(rows).sort_values("vs_random_pp", ascending=False)
    res.to_csv(OUT_DIR / "direction_test.csv", index=False)
    print(res.to_string(index=False, float_format=lambda v: f"{v:,.1f}"))

    best = res.iloc[0]
    print(f"\nbest: {best['feature']} ({best['take']}) at "
          f"{best['up_first%']:.1f}% vs {base:.1f}% random "
          f"= {best['vs_random_pp']:+.1f}pp")
    if best["vs_random_pp"] < 3:
        print("\nNo feature moves direction by more than a few points. That is the\n"
              "finding: this data predicts HOW MUCH a coin moves, not WHICH WAY.")
    print(f"\n-> {OUT_DIR / 'direction_test.csv'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
