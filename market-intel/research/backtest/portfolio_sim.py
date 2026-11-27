#!/usr/bin/env python3
"""
Portfolio simulation — the honest version of the ranking strategy.

    python portfolio_sim.py --pump 5 --top-k 3
    python portfolio_sim.py --compare          # score vs random vs cohort

Every earlier result here counted each spike-day as an independent event. They
are not: a coin that spikes on twenty consecutive days before running counts as
twenty winners, and their 30-day forward windows overlap almost completely. That
inflates every significance number in this repo.

Simulating an actual portfolio fixes it at the source and is what you would
really do anyway:

  * one position per symbol at a time — no re-buying something already held,
    which removes the overlap AND the repeat-picking concentration problem
  * a cap on concurrent positions, so capital is finite
  * entry at the next bar's open, stop wins same-bar ties
  * taker fees plus REAL funding charged over the actual holding period

The control is the same machine picking at random from the same daily cohorts
under the same constraints. Any difference is selection skill and nothing else.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from vss import funding, klines                            # noqa: E402
from vss.config import OUT_DIR                             # noqa: E402

# Only features that survived re-testing on 525 symbols x 698 days.
# `oi_usd` and `top_pos_ratio` are deliberately excluded: both had |t| > 5 on
# the small sample and REVERSED SIGN on the large one.
PRICE = {"ret_prior_7d": "low", "drawdown_30d": "low",
         "range_pos_30d": "low", "rvol_1d": "high"}

_K: dict[str, pd.DataFrame] = {}
_F: dict[str, pd.DataFrame] = {}


def kl(sym: str) -> pd.DataFrame:
    if sym not in _K:
        if len(_K) >= 24:
            _K.pop(next(iter(_K)))
        _K[sym] = klines.load("um", sym)[["ts", "open", "high", "low", "close"]]
    return _K[sym]


def score(g: pd.DataFrame, spec: dict) -> pd.Series:
    parts = []
    for c, d in spec.items():
        r = g[c].rank(pct=True)
        parts.append(r if d == "low" else 1 - r)
    return pd.concat(parts, axis=1).mean(axis=1)


def trade(sym: str, ts0: int, tp: float, sl: float, hold_bars: int,
          fee: float) -> dict | None:
    d = kl(sym)
    TS = d["ts"].to_numpy()
    i = int(np.searchsorted(TS, ts0))
    e = i + 1
    if e + hold_bars >= len(d):
        return None
    entry = d["open"].to_numpy()[e]
    if not np.isfinite(entry) or entry <= 0:
        return None
    hi = d["high"].to_numpy()[e:e + hold_bars]
    lo = d["low"].to_numpy()[e:e + hold_bars]
    cl = d["close"].to_numpy()[e:e + hold_bars]
    ts = TS[e:e + hold_bars]

    th = np.argmax(hi >= entry * tp) if (hi >= entry * tp).any() else 10 ** 9
    sh = np.argmax(lo <= entry * (1 - sl)) if (lo <= entry * (1 - sl)).any() else 10 ** 9
    if sh <= th and sh < 10 ** 9:            # tie -> stop
        gross, k, why = -sl, sh, "sl"
    elif th < 10 ** 9:
        gross, k, why = tp - 1, th, "tp"
    else:
        gross, k, why = cl[-1] / entry - 1.0, len(cl) - 1, "timeout"

    f = funding.cost("um", sym, int(ts[0]), int(ts[k]), 1, _F)
    f = 0.0 if not np.isfinite(f) else f
    return {"symbol": sym, "entry_ts": int(ts[0]), "exit_ts": int(ts[k]),
            "gross": gross, "net": gross - fee - f, "funding": f,
            "reason": why, "days": (ts[k] - ts[0]) / 86_400_000}


def run(ev: pd.DataFrame, mode: str, top_k: int, max_open: int, tp: float,
        sl: float, hold_days: int, fee: float, seed: int = 0) -> pd.DataFrame:
    """mode: 'score' | 'random' | 'all'."""
    rng = np.random.default_rng(seed)
    hold_bars = hold_days * 1440
    open_until: dict[str, int] = {}          # symbol -> exit ts
    trades: list[dict] = []

    for day, g in ev.groupby("day"):
        g = g.dropna(subset=list(PRICE))
        if len(g) < top_k + 1:
            continue
        day_ts = int(g["ts"].min())
        # release positions that have closed
        open_until = {s: t for s, t in open_until.items() if t > day_ts}

        if mode == "all":
            cand = g
        else:
            free = g[~g["symbol"].isin(open_until)]
            if free.empty:
                continue
            if len(open_until) >= max_open:
                continue
            room = min(top_k, max_open - len(open_until))
            if mode == "score":
                cand = free.loc[score(free, PRICE).nsmallest(room).index]
            else:
                cand = free.sample(min(room, len(free)),
                                   random_state=int(rng.integers(1 << 31)))

        for _, r in cand.iterrows():
            t = trade(r["symbol"], int(r["ts"]), tp, sl, hold_bars, fee)
            if t is None:
                continue
            t["day"] = day
            t["mult"] = r["mult"]
            trades.append(t)
            if mode != "all":
                open_until[r["symbol"]] = t["exit_ts"]
    return pd.DataFrame(trades)


def summarise(t: pd.DataFrame, label: str, pump: float) -> dict:
    if t.empty:
        return {"strategy": label, "n": 0}
    net = t["net"].to_numpy()
    return {
        "strategy": label,
        "n": len(t),
        "symbols": t["symbol"].nunique(),
        "win%": round(float((net > 0).mean() * 100), 1),
        f"hit_{pump:g}x%": round(float((t["mult"] >= pump).mean() * 100), 1),
        "EV%": round(float(net.mean() * 100), 2),
        "median%": round(float(np.median(net) * 100), 2),
        "funding%": round(float(t["funding"].mean() * 100), 2),
        "hold_d": round(float(t["days"].mean()), 1),
        "total%": round(float(net.sum() * 100), 0),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pump", type=float, default=5.0)
    ap.add_argument("--top-k", type=int, default=3)
    ap.add_argument("--max-open", type=int, default=30)
    ap.add_argument("--tp", type=float, default=5.0)
    ap.add_argument("--sl", type=float, default=0.60)
    ap.add_argument("--hold-days", type=int, default=30)
    ap.add_argument("--fee", type=float, default=0.002)
    ap.add_argument("--seeds", type=int, default=3)
    ap.add_argument("--compare", action="store_true")
    args = ap.parse_args()

    ev = pd.read_csv("out/daily_cohorts.csv", parse_dates=["day"])
    print(f"{len(ev):,} spike-days | {ev.symbol.nunique()} symbols | "
          f"{ev.day.nunique()} days")
    print(f"portfolio: top-{args.top_k}/day, max {args.max_open} open, "
          f"one position per symbol, TP {args.tp:g}x SL -{args.sl:.0%}, "
          f"{args.hold_days}d, {args.fee:.2%} fees + real funding\n")

    rows = []
    s = run(ev, "score", args.top_k, args.max_open, args.tp, args.sl,
            args.hold_days, args.fee)
    rows.append(summarise(s, "score", args.pump))
    s.to_csv(OUT_DIR / "portfolio_trades.csv", index=False)

    if args.compare:
        for seed in range(args.seeds):
            r = run(ev, "random", args.top_k, args.max_open, args.tp, args.sl,
                    args.hold_days, args.fee, seed=seed + 1)
            rows.append(summarise(r, f"random#{seed + 1}", args.pump))

    print(pd.DataFrame(rows).to_string(index=False))

    if not s.empty:
        s["q"] = s["day"].dt.tz_localize(None).dt.to_period("Q")
        print("\nby quarter (score):")
        for q, sub in s.groupby("q"):
            print(f"   {q}  n={len(sub):>4}  EV {sub['net'].mean() * 100:+7.2f}%  "
                  f"win {(sub['net'] > 0).mean() * 100:5.1f}%  "
                  f"hit{args.pump:g}x {(sub['mult'] >= args.pump).mean() * 100:5.1f}%")
        print(f"\n  positions are non-overlapping per symbol, so these trades are "
              f"independent\n  in a way the earlier spike-day counts were not.")
    print(f"\n-> {OUT_DIR / 'portfolio_trades.csv'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
