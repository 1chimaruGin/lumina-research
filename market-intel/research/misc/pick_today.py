#!/usr/bin/env python3
"""
Pick 3 out of today's ~100 spiked coins.

    python pick_today.py                      # today, using stored klines
    python pick_today.py --refresh            # pull fresh bars first
    python pick_today.py --date 2026-07-20    # replay a past day
    python pick_today.py --review 30          # what it picked, and what happened

WHAT THIS ACTUALLY DOES — read before using it.

It ranks the day's spiked coins and names the top few. Measured honestly, it
selects coins that MOVE, not coins that go UP:

    symmetric barrier race, 7 days, does +X% come before -X%
        +/-10%   picks 49.0%   random 47.7%
        +/-20%   picks 54.8%   random 54.0%
        +/-50%   picks 83.8%   random 83.6%

Identical to random at every distance. The score DOES find bigger moves than
random (4.3% of picks reach +50% in 3 days vs 1.4%), and it produces -20%
drawdowns just as disproportionately (11.2% vs 4.9%). Same fact, both signs.

So this is a VOLATILITY ranker. Use it to decide where something is about to
happen, never to decide which way. Direction has been tested across price,
volume, open interest, positioning, trade-level flow, news and on-chain wallet
data, and none supplied it — see direction_test.py, the tool that settles this
for any new feature.

The four components (each ranked within the day so market mood cancels):

    worst 7-day return            (ret_prior_7d, low)
    furthest below its 30d high   (drawdown_30d, low)
    nearest the bottom of its 30d range (range_pos_30d, low)
    highest recent volatility     (rvol_1d, high)

Spike SIZE is deliberately excluded — anti-predictive in five separate tests.

`--review` replays past days with no hindsight in the ranking; trust it over the
headline lift numbers.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from vss import klines, universe                          # noqa: E402
from vss.config import OUT_DIR                            # noqa: E402

# WHAT THIS SCORE ACTUALLY SELECTS: movement, not direction.
#
# Measured on a SYMMETRIC barrier race (does +X% get touched before -X%, both
# the same distance from entry, so volatility cancels), these picks are
# indistinguishable from randomly chosen coins out of the same day's cohort:
#
#     +/-10%   picks 49.0%   random 47.7%
#     +/-20%   picks 54.8%   random 54.0%
#     +/-30%   picks 69.8%   random 69.7%
#     +/-50%   picks 83.8%   random 83.6%
#
# The score does find bigger moves than random — 4.3% of picks reach +50% in 3
# days against 1.4% for random — but it ALSO produces a -20% drawdown 11.2% of
# the time against random's 4.9%. Both are the same fact: it selects volatile
# coins. Ranking on "P(reaches +X%)" rewards volatility and reads as a pump
# signal, which is how this went unnoticed for so long.
#
# Up and down are therefore shown together below. Never quote one alone.
PUMP_ODDS = [
    # multiple, P(peak >= mult), P(random peak >= mult), P(trough <= -20%)
    (1.10, 76.0, 68.5), (1.20, 57.8, 47.4), (1.50, 28.5, 18.3),
    (2.00, 9.9, 6.6), (3.00, 4.2, 2.0), (5.00, 1.2, 0.8),
]
DOWNSIDE = "picks fall -20% in 11.2% of cases (random 4.9%); median trough -8.2%"

# THE STRONGEST FILTER FOUND — apply before ranking.
# >=4 spikes in 7d AND price within 5% of the spikes' volume-weighted price.
# 28.3% pump rate vs a 14.5% base, positive in 6 of 6 quarters. Repeated spikes
# while price refuses to move; NOT "spike then dip" (the dipped bucket is worse).
CLUSTER_FILTER = {"min_spikes_7d": 4, "vwap_band": (0.95, 1.05)}

# low value is good; rvol is inverted so that "low score = better pick"
SCORE_PARTS = {
    "ret_prior_7d": ("low", "worst 7d return"),
    "drawdown_30d": ("low", "below its 30d high"),
    "range_pos_30d": ("low", "position in 30d range"),
    "rvol_1d": ("high", "recent volatility"),
}


def spikes_on_day(symbol: str, market: str, day: pd.Timestamp, t1: float,
                  t5: float, ma_n: int, min_qv: float) -> dict | None:
    """Features for `symbol` on `day`, using only bars up to the spike."""
    df = klines.load(market, symbol)
    if len(df) < 45 * 1440:
        return None
    dt = pd.to_datetime(df["ts"], unit="ms", utc=True)
    d0 = day.tz_convert("UTC") if day.tzinfo else day.tz_localize("UTC")
    mask = (dt >= d0) & (dt < d0 + timedelta(days=1))
    if not mask.any():
        return None

    v = df["volume"].astype(float)
    qv = df["quote_volume"].astype(float)
    c = df["close"].astype(float)
    h = df["high"].astype(float)
    l = df["low"].astype(float)

    prev = v.shift(1)
    ma = v.shift(1).rolling(ma_n, min_periods=ma_n).mean()
    r5 = v / prev.where(prev > 0)
    r1 = v / ma.where(ma > 0)
    hit = ((r5 >= t5) & (r1 >= t1) & (qv >= min_qv)).fillna(False) & mask
    if not hit.any():
        return None

    idx = np.flatnonzero(hit.to_numpy())
    big = idx[np.argmax(r1.to_numpy()[idx])]          # the day's biggest spike

    high30 = h.shift(1).rolling(30 * 1440, min_periods=1440).max()
    low30 = l.shift(1).rolling(30 * 1440, min_periods=1440).min()
    rng = (high30 - low30).replace(0, np.nan)
    rvol = np.log(c / c.shift(1)).rolling(1440, min_periods=240).std().shift(1)
    ret7 = c.shift(1) / c.shift(1 + 7 * 1440) - 1.0

    day_start = int(np.flatnonzero(mask.to_numpy())[0])
    return {
        "symbol": symbol,
        "ts": int(df["ts"].iat[big]),
        "spike_time": pd.to_datetime(df["ts"].iat[big], unit="ms", utc=True),
        "price": float(c.iat[big]),
        "bar": int(big),
        "n_bars": len(df),
        "ma_ratio": float(r1.iat[big]),
        "prev_ratio": float(r5.iat[big]),
        "spike_qv": float(qv.iat[big]),
        "n_spikes": int((idx <= big).sum()),
        "ret_prior_7d": float(ret7.iat[big]) if np.isfinite(ret7.iat[big]) else np.nan,
        "drawdown_30d": (float(c.iat[big] / high30.iat[big] - 1.0)
                         if np.isfinite(high30.iat[big]) and high30.iat[big] > 0 else np.nan),
        "range_pos_30d": (float((c.iat[big] - low30.iat[big]) / rng.iat[big])
                          if np.isfinite(rng.iat[big]) else np.nan),
        "rvol_1d": float(rvol.iat[big]) if np.isfinite(rvol.iat[big]) else np.nan,
        "ret_today": (float(c.iat[big] / c.iat[day_start] - 1.0)
                      if c.iat[day_start] > 0 else 0.0),
    }


def score_cohort(df: pd.DataFrame) -> pd.DataFrame:
    """Rank each component within the cohort; low combined score = better pick."""
    out = df.copy()
    parts = []
    for col, (direction, _) in SCORE_PARTS.items():
        if col not in out.columns:
            continue
        r = out[col].rank(pct=True)
        parts.append(r if direction == "low" else 1 - r)
        out[f"rank_{col}"] = (r if direction == "low" else 1 - r)
    out["score"] = pd.concat(parts, axis=1).mean(axis=1) if parts else np.nan
    return out.sort_values("score")


def outcome(symbol: str, market: str, ts: int, horizon_days: int) -> dict:
    """What actually happened after a pick (only if the data exists yet)."""
    df = klines.load(market, symbol)
    i = int(np.searchsorted(df["ts"].to_numpy(), ts))
    e = i + 1
    n = len(df)
    if e >= n:
        return {}
    entry = float(df["open"].to_numpy()[e])
    end = min(e + horizon_days * 1440, n)
    hi = df["high"].to_numpy()[e:end]
    lo = df["low"].to_numpy()[e:end]
    cl = df["close"].to_numpy()[e:end]
    if len(hi) == 0 or entry <= 0:
        return {}
    return {
        "entry": entry,
        "peak_mult": float(hi.max() / entry),
        "worst": float(lo.min() / entry - 1.0),
        "last": float(cl[-1] / entry - 1.0),
        "days_seen": round(len(hi) / 1440, 1),
        "complete": end - e >= horizon_days * 1440,
    }


def build_cohort(syms, market, day, args) -> pd.DataFrame:
    rows = []
    for s in syms:
        r = spikes_on_day(s, market, day, args.t1, args.t5, args.ma_n, args.min_qv)
        if r:
            rows.append(r)
    return pd.DataFrame(rows)


def show_picks(cohort: pd.DataFrame, day, args, with_outcome: bool) -> pd.DataFrame:
    ranked = score_cohort(cohort)
    picks = ranked.head(args.top_k)

    print(f"\n{'=' * 78}")
    print(f"{day:%Y-%m-%d}   {len(cohort)} coins spiked   "
          f"(1m>={args.t1:g}x AND 5m>={args.t5:g}x)")
    print(f"{'=' * 78}")
    if len(cohort) < args.top_k + 1:
        print("  cohort too small to be a real choice")
        return picks

    print(f"\nTOP {args.top_k} — lowest combined score (most beaten-down):\n")
    for n, (_, r) in enumerate(picks.iterrows(), 1):
        print(f"  {n}. {r['symbol']:<14} ${r['price']:<12.8g} "
              f"spike {r['spike_time']:%H:%M}  ma×{r['ma_ratio']:.0f}  "
              f"${r['spike_qv']:,.0f}")
        print(f"     7d {r['ret_prior_7d'] * 100:+6.1f}%   "
              f"below 30d high {r['drawdown_30d'] * 100:+6.1f}%   "
              f"30d range pos {r['range_pos_30d']:.2f}   "
              f"rvol {r['rvol_1d'] * 100:.2f}%")
        if with_outcome:
            o = outcome(r["symbol"], args.market, int(r["ts"]), args.horizon_days)
            if o:
                tag = "" if o["complete"] else f" (only {o['days_seen']}d of data)"
                print(f"     → peak {o['peak_mult']:.2f}x   worst {o['worst'] * 100:+.1f}%"
                      f"   last {o['last'] * 100:+.1f}%{tag}")
        print()

    print("  P(peak >= X within 30d) for picks like these, vs a random coin")
    print("  from the same day's cohort:\n")
    print(f"    {'move':>8}{'picks':>9}{'random':>9}{'lift':>8}")
    for mult, pk, rnd in PUMP_ODDS:
        label = f"+{(mult - 1) * 100:.0f}%" if mult < 2 else f"{mult:g}x"
        print(f"    {label:>8}{pk:>8.1f}%{rnd:>8.1f}%{pk / rnd:>7.2f}x")
    print(f"\n  DOWNSIDE: {DOWNSIDE}")
    print("  A symmetric barrier test (+X% before -X%) puts these picks at 49-84%")
    print("  up-first — the SAME as random coins from the same cohort. This score")
    print("  selects coins that MOVE, not coins that go UP. Treat every number")
    print("  above as a volatility forecast, not a direction forecast.")
    return picks


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--market", default="um")
    ap.add_argument("--date", help="YYYY-MM-DD; default = latest day with data")
    ap.add_argument("--top-k", type=int, default=3)
    ap.add_argument("--t1", type=float, default=50.0)
    ap.add_argument("--t5", type=float, default=150.0)
    ap.add_argument("--ma-n", type=int, default=10)
    ap.add_argument("--min-qv", type=float, default=5_000.0)
    ap.add_argument("--horizon-days", type=int, default=30)
    ap.add_argument("--refresh", action="store_true",
                    help="top up klines over REST before picking")
    ap.add_argument("--review", type=int, metavar="N",
                    help="replay the last N days and score the picks")
    ap.add_argument("--symbols")
    args = ap.parse_args()

    syms = ([s.strip().upper() for s in args.symbols.split(",")]
            if args.symbols else klines.stored_symbols(args.market))
    if not syms:
        sys.exit("no stored data — run: python vss.py download")

    if args.refresh:
        print(f"refreshing {len(syms)} symbols over REST …")
        asyncio.run(klines.update_tail(args.market, syms))

    latest = max(pd.to_datetime(klines.load(args.market, s)["ts"].iloc[-1],
                                unit="ms", utc=True)
                 for s in syms[:20])

    if args.review:
        # One pass per symbol instead of reloading every parquet for every day
        # — the naive version is 304 x N reads and never finishes.
        from rank_daily import daily_events
        hb = args.horizon_days * 1440
        print(f"replaying {len(syms)} symbols, {args.horizon_days}d outcome window "
              f"(one pass per symbol) …")
        parts = []
        for sym in syms:
            e = daily_events(sym, args.market, args.t1, args.t5, args.ma_n,
                             args.min_qv, hb)
            if not e.empty:
                parts.append(e)
        if not parts:
            sys.exit("no spike-days with a full forward window")
        ev = pd.concat(parts, ignore_index=True)
        ev = ev[ev["day"] >= ev["day"].max() - pd.Timedelta(days=args.review)]

        recs = []
        for day, g in ev.groupby("day"):
            if len(g) < args.top_k + 1:
                continue
            picks = score_cohort(g).head(args.top_k)
            base_any = 1 - (1 - (g["mult"] >= 2).mean()) ** args.top_k
            recs.append({
                "day": day.date(),
                "cohort": len(g),
                "pick_best_mult": float(picks["mult"].max()),
                "pick_mean_mult": float(picks["mult"].mean()),
                "cohort_mean_mult": float(g["mult"].mean()),
                "pick_2x": int((picks["mult"] >= 2).any()),
                "random_2x": base_any,
                "picks": ",".join(picks["symbol"].tolist()),
            })
        if not recs:
            sys.exit("no reviewable days")
        R = pd.DataFrame(recs)
        R.to_csv(OUT_DIR / "pick_review.csv", index=False)
        print(f"\n{'day':<12}{'coins':>6}{'best':>8}{'2x?':>5}"
              f"{'picks avg':>11}{'cohort avg':>12}   picks")
        for _, r in R.iterrows():
            print(f"{str(r['day']):<12}{r['cohort']:>6}{r['pick_best_mult']:>7.2f}x"
                  f"{'  Y' if r['pick_2x'] else '  .':>5}"
                  f"{r['pick_mean_mult']:>10.2f}x{r['cohort_mean_mult']:>11.2f}x"
                  f"   {r['picks']}")
        print(f"\n  days reviewed        : {len(R)}")
        print(f"  a 2x among the picks : {R['pick_2x'].mean() * 100:.0f}% of days")
        print(f"  same, picking at random: {R['random_2x'].mean() * 100:.0f}% of days")
        lift = R['pick_2x'].mean() / max(R['random_2x'].mean(), 1e-9)
        print(f"  lift                 : {lift:.2f}x")
        print(f"  mean peak multiple   : picks {R['pick_mean_mult'].mean():.2f}x "
              f"vs cohort {R['cohort_mean_mult'].mean():.2f}x")
        print(f"\n  review -> {OUT_DIR / 'pick_review.csv'}")
        return 0

    day = (pd.Timestamp(args.date, tz="UTC") if args.date else latest.normalize())
    cohort = build_cohort(syms, args.market, day, args)
    if cohort.empty:
        sys.exit(f"no spikes on {day:%Y-%m-%d} — loosen --t1/--t5 or pick another date")
    ranked = score_cohort(cohort)
    ranked.to_csv(OUT_DIR / "cohort_today.csv", index=False)
    # a past day can be scored; today cannot
    with_outcome = (latest - day).days >= 1
    show_picks(cohort, day, args, with_outcome)
    print(f"  full cohort -> {OUT_DIR / 'cohort_today.csv'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
