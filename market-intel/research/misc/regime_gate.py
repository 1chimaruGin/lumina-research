#!/usr/bin/env python3
"""
Regime gating — the only lever that moves the 90% arithmetic.

    python regime_gate.py --barrier 0.10 --days 7
    python regime_gate.py --barrier 0.20 --days 7 --show-months

Precision on a GO call obeys Bayes:

    LR needed for 90% precision  =  9 x (1 - base) / base

At the +50%/3d base rate of 1.43% that demands a 622x likelihood ratio. The best
LR measured anywhere in this project is ~4x. No feature closes a 155x gap.

But the requirement collapses as the base rate rises: 36x at a 20% base, 6x at
60%, 3.9x at 70%. And the base rate is not a constant — the fraction of spiked
coins that go up first swings from 28% to 77% BY QUARTER. That is the market
regime, and it moves direction roughly ten times more than any coin-level
feature measured here.

So the only combination where 90% is reachable is: pick an event with a high
base rate, gate on regime to push that base rate higher still, and spend the
modest coin-selection edge on top.

Regime is measured ONLY from data available at the spike bar — BTC's trailing
return and the breadth of the universe over prior days. Nothing forward-looking.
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
        _C[sym] = klines.load("um", sym)[["ts", "open", "high", "low", "close"]]
    return _C[sym]


def btc_regime() -> pd.DataFrame:
    """Daily BTC trailing returns — known at the start of each day."""
    d = klines.load("um", "BTCUSDT")
    if d.empty:
        return pd.DataFrame()
    d = d.copy()
    d["day"] = pd.to_datetime(d["ts"], unit="ms", utc=True).dt.floor("D")
    daily = d.groupby("day")["close"].last().to_frame("btc")
    # shift(1) so a day's regime uses only prior days
    daily["btc_ret_1d"] = daily["btc"].pct_change().shift(1)
    daily["btc_ret_7d"] = daily["btc"].pct_change(7).shift(1)
    daily["btc_ret_30d"] = daily["btc"].pct_change(30).shift(1)
    daily["btc_above_30d"] = (
        daily["btc"] > daily["btc"].rolling(30).mean()).shift(1).astype(float)
    return daily.reset_index()


def race(df: pd.DataFrame, barrier: float, days: int) -> tuple[int, int]:
    """(+X% first, -X% first) — equal distance, so volatility cancels."""
    H = days * 1440
    up = dn = 0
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
    return up, dn


def lr_needed(base: float, precision: float = 0.90) -> float:
    if base <= 0 or base >= 1:
        return np.inf
    return (precision / (1 - precision)) * (1 - base) / base


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--barrier", type=float, default=0.10)
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--sample", type=int, default=6000,
                    help="cap events per bucket to keep runtime sane")
    args = ap.parse_args()

    ev = pd.read_csv("out/daily_cohorts.csv", parse_dates=["day"])
    reg = btc_regime()
    if reg.empty:
        sys.exit("no BTCUSDT klines — cannot compute regime")
    ev = ev.merge(reg, on="day", how="inner").dropna(subset=["btc_ret_7d"])
    print(f"{len(ev):,} spike-days with regime | +/-{args.barrier:.0%} / {args.days}d")
    print("target event: does +X% come before -X%\n")

    def measure(sub, label):
        if len(sub) > args.sample:
            sub = sub.sample(args.sample, random_state=1)
        u, d = race(sub, args.barrier, args.days)
        n = u + d
        if n < 100:
            return None
        base = u / n
        return {"regime": label, "n": n, "base_rate%": base * 100,
                "LR_for_90%": lr_needed(base)}

    rows = [measure(ev, "ALL (no gate)")]

    q = ev["btc_ret_7d"].quantile([0.25, 0.5, 0.75]).to_list()
    buckets = [
        ("BTC 7d < %.1f%% (worst quartile)" % (q[0] * 100), ev["btc_ret_7d"] <= q[0]),
        ("BTC 7d %.1f..%.1f%%" % (q[0] * 100, q[2] * 100),
         (ev["btc_ret_7d"] > q[0]) & (ev["btc_ret_7d"] < q[2])),
        ("BTC 7d > %.1f%% (best quartile)" % (q[2] * 100), ev["btc_ret_7d"] >= q[2]),
        ("BTC above its 30d mean", ev["btc_above_30d"] == 1),
        ("BTC below its 30d mean", ev["btc_above_30d"] == 0),
        ("BTC 7d > 0 AND above 30d mean",
         (ev["btc_ret_7d"] > 0) & (ev["btc_above_30d"] == 1)),
    ]
    for lab, m in buckets:
        r = measure(ev[m], lab)
        if r:
            rows.append(r)

    res = pd.DataFrame([r for r in rows if r])
    res.to_csv(OUT_DIR / "regime_gate.csv", index=False)
    print(res.to_string(index=False, float_format=lambda v: f"{v:,.1f}"))

    best = res.loc[res["base_rate%"].idxmax()]
    print(f"\nbest regime: {best['regime']}")
    print(f"  base rate {best['base_rate%']:.1f}%  ->  needs {best['LR_for_90%']:.1f}x "
          f"likelihood ratio for 90% precision")
    print(f"  best LR measured in this project: ~4x (movement), ~1.1x (direction)")
    if best["LR_for_90%"] <= 4:
        print("  >>> WITHIN REACH of the measured movement edge")
    else:
        print(f"  >>> still {best['LR_for_90%'] / 4:.1f}x beyond the measured edge")
    print(f"\n-> {OUT_DIR / 'regime_gate.csv'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
