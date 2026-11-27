#!/usr/bin/env python3
"""
Given the coins that spiked TODAY, which one goes 5x?

    python rank_daily.py --pump 5 --horizon-days 30 --top-k 3
    python rank_daily.py --pump 10 --horizon-days 45

This is a ranking problem, not a per-trade problem. Every day some set of coins
super-spikes; you only take a handful, and one 5x pays for a lot of nothing. So
the question is not "does a spike predict a pump" — it is "among the coins that
spiked on the same day, does anything sort the 5x from the rest?"

Why the cohort matters
----------------------
Scoring each spike against a fixed global threshold silently mixes in the
market. A day when everything rips makes every signal look brilliant; a dead
week makes them all look broken. Ranking WITHIN a day cancels that: the coins
being compared shared the same tape, the same BTC move, the same session. What
is left is genuine cross-sectional selection skill.

Metric: precision@k. If you took the top k coins by some feature each day, how
often was a 5x among them — against the same day's cohort base rate, which is
what you would have got by picking at random from the same list.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

from vss import klines                                    # noqa: E402
from vss.config import OUT_DIR                            # noqa: E402

CHART_DIR = OUT_DIR / "charts"

FEATURES = {
    "ma_ratio": "spike size vs its own 10-bar mean",
    "prev_ratio": "spike vs the previous bar",
    "spike_qv": "dollars traded in the spike bar",
    "day_qv": "dollars traded that day up to the spike",
    "base_qv": "the pair's normal minute volume",
    "n_spikes_day": "spikes already seen that day",
    "ret_day": "move from the day's open to the spike bar",
    "ret_prior_7d": "trend over the previous week",
    "drawdown_30d": "how far below its 30d high it sits",
    "range_pos_30d": "position in the 30d range (0 = at the low)",
    "rvol_1d": "realised volatility that day",
    "taker_buy_share": "share of the spike bought at the offer",
    "age_days": "days since the pair listed",
    "mcap_proxy": "price x trailing-24h volume (crude size proxy)",
}


def daily_events(symbol: str, market: str, t1: float, t5: float, ma_n: int,
                 min_qv: float, horizon_bars: int) -> pd.DataFrame:
    """One row per (symbol, day) on which the coin spiked at least once."""
    df = klines.load(market, symbol)
    if len(df) < horizon_bars + 5000:
        return pd.DataFrame()

    v = df["volume"].astype(float)                 # base volume, as TradingView
    qv = df["quote_volume"].astype(float)
    c = df["close"].astype(float)
    h = df["high"].astype(float)
    o = df["open"].astype(float)

    prev = v.shift(1)
    ma = v.shift(1).rolling(ma_n, min_periods=ma_n).mean()
    r5 = v / prev.where(prev > 0)
    r1 = v / ma.where(ma > 0)
    hit = ((r5 >= t5) & (r1 >= t1) & (qv >= min_qv)).fillna(False)
    if not hit.any():
        return pd.DataFrame()

    # forward max multiple from the next bar's open
    hi = h.to_numpy(float)
    fwd_hi = (pd.Series(hi[::-1]).rolling(horizon_bars, min_periods=horizon_bars)
              .max().to_numpy()[::-1])
    op = o.to_numpy(float)
    n = len(df)

    dt = pd.to_datetime(df["ts"], unit="ms", utc=True)
    day = dt.dt.floor("D")

    # context series (all shifted so nothing peeks at the current bar)
    ret_prior_7d = c.shift(1) / c.shift(1 + 7 * 1440) - 1.0
    high_30d = h.shift(1).rolling(30 * 1440, min_periods=1440).max()
    low_30d = l30 = h.shift(1).rolling(30 * 1440, min_periods=1440).min()
    low_30d = df["low"].astype(float).shift(1).rolling(30 * 1440, min_periods=1440).min()
    rng = (high_30d - low_30d).replace(0, np.nan)
    rvol = np.log(c / c.shift(1)).rolling(1440, min_periods=240).std().shift(1)
    taker = (df["taker_buy_quote"].astype(float) / qv.where(qv > 0)).fillna(0.5)

    idx = np.flatnonzero(hit.to_numpy())
    rows = []
    for d, grp in pd.Series(idx).groupby(day.to_numpy()[idx]):
        ii = grp.to_numpy()
        big = ii[np.argmax(r1.to_numpy()[ii])]      # the day's biggest spike
        if big + 1 + horizon_bars >= n:
            continue
        entry = op[big + 1]
        if not np.isfinite(entry) or entry <= 0:
            continue
        # Everything below must be knowable AT the spike bar. Using the day's
        # full close/volume would be look-ahead: entry happens mid-day, so the
        # rest of that day has not occurred yet.
        day_mask = (day == d).to_numpy()
        day_start = int(np.flatnonzero(day_mask)[0])
        c_arr = c.to_numpy()
        qv_arr = qv.to_numpy()
        sofar = slice(day_start, big + 1)           # day open .. spike bar
        rows.append({
            "symbol": symbol,
            "day": pd.Timestamp(d),
            "ts": int(df["ts"].iat[big]),
            "entry": entry,
            "mult": fwd_hi[big + 1] / entry,        # peak multiple reached
            "ma_ratio": r1.iat[big],
            "prev_ratio": r5.iat[big],
            "spike_qv": qv.iat[big],
            "day_qv": qv_arr[sofar].sum(),          # only up to the spike
            "base_qv": qv.shift(1).rolling(ma_n).mean().iat[big],
            "n_spikes_day": int((ii <= big).sum()),  # spikes so far today
            "ret_day": (c_arr[big] / c_arr[day_start] - 1.0)
                       if c_arr[day_start] > 0 else 0.0,   # day open -> spike
            "ret_prior_7d": ret_prior_7d.iat[big],
            "drawdown_30d": c.iat[big] / high_30d.iat[big] - 1.0
                            if np.isfinite(high_30d.iat[big]) and high_30d.iat[big] > 0 else np.nan,
            "range_pos_30d": ((c.iat[big] - low_30d.iat[big]) / rng.iat[big])
                             if np.isfinite(rng.iat[big]) else np.nan,
            "rvol_1d": rvol.iat[big],
            "taker_buy_share": taker.iat[big],
            "age_days": big / 1440.0,
            "mcap_proxy": c.iat[big] * qv_arr[max(0, big - 1440):big + 1].sum(),
        })
    return pd.DataFrame(rows)


def precision_at_k(ev: pd.DataFrame, feature: str, k: int,
                   ascending: bool = False) -> dict:
    """Take the top k of each day's cohort by `feature`; how often a winner?"""
    picks, cohort_rates, days_used = [], [], 0
    for _, grp in ev.groupby("day"):
        if len(grp) < k + 1:            # need a real choice to be made
            continue
        days_used += 1
        cohort_rates.append(grp["win"].mean())
        top = grp.nsmallest(k, feature) if ascending else grp.nlargest(k, feature)
        picks.append(top["win"].max())   # did ANY of the k hit?
    if not picks:
        return {}
    base_any = float(np.mean([1 - (1 - r) ** k for r in cohort_rates]))
    return {
        "feature": feature,
        "days": days_used,
        "hit_rate": float(np.mean(picks)),
        "random_k": base_any,
        "lift": float(np.mean(picks) / base_any) if base_any > 0 else np.nan,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--market", default="um")
    ap.add_argument("--pump", type=float, default=5.0, help="target multiple, 5 = 5x")
    ap.add_argument("--horizon-days", type=int, default=30)
    ap.add_argument("--top-k", type=int, default=3)
    ap.add_argument("--t1", type=float, default=20.0, help="volume/SMA leg")
    ap.add_argument("--t5", type=float, default=50.0, help="volume/prev-bar leg")
    ap.add_argument("--ma-n", type=int, default=10)
    ap.add_argument("--min-qv", type=float, default=5_000.0)
    ap.add_argument("--symbols")
    args = ap.parse_args()

    syms = ([s.strip().upper() for s in args.symbols.split(",")]
            if args.symbols else klines.stored_symbols(args.market))
    if not syms:
        sys.exit("no stored data — run: python vss.py download")

    hb = args.horizon_days * 1440
    print(f"scanning {len(syms)} symbols | spike = 1m>={args.t1:g}x AND "
          f"5m>={args.t5:g}x | target {args.pump:g}x within {args.horizon_days}d")

    parts = []
    for s in syms:
        e = daily_events(s, args.market, args.t1, args.t5, args.ma_n,
                         args.min_qv, hb)
        if not e.empty:
            parts.append(e)
    if not parts:
        sys.exit("no spike-days found")

    ev = pd.concat(parts, ignore_index=True)
    ev["win"] = (ev["mult"] >= args.pump).astype(int)
    ev.to_csv(OUT_DIR / "daily_cohorts.csv", index=False)

    cohort = ev.groupby("day").size()
    print(f"\n{'=' * 80}")
    print(f"{len(ev):,} spike-days across {ev['symbol'].nunique()} symbols, "
          f"{ev['day'].nunique()} days")
    print(f"cohort size: median {cohort.median():.0f} coins/day, "
          f"max {cohort.max():.0f}")
    print(f"{args.pump:g}x within {args.horizon_days}d happened "
          f"{ev['win'].sum():,} times = {ev['win'].mean() * 100:.2f}% of spike-days")
    print(f"best multiple seen: {ev['mult'].max():.1f}x "
          f"({ev.loc[ev['mult'].idxmax(), 'symbol']})")
    print(f"{'=' * 80}")

    if ev["win"].sum() < 20:
        print(f"\n⚠ only {ev['win'].sum()} winners in the whole sample. Any ranking "
              f"result below is built on too few positives to trust — lower "
              f"--pump or widen --horizon-days.")

    rows = []
    for f in FEATURES:
        if f not in ev.columns:
            continue
        for asc in (False, True):
            r = precision_at_k(ev, f, args.top_k, ascending=asc)
            if r:
                r["direction"] = "lowest" if asc else "highest"
                r["desc"] = FEATURES[f]
                rows.append(r)
    if not rows:
        sys.exit("not enough multi-coin days to rank")

    res = pd.DataFrame(rows).sort_values("lift", ascending=False)
    res.to_csv(OUT_DIR / "ranking_features.csv", index=False)

    print(f"\nPICKING THE TOP {args.top_k} OF EACH DAY'S COHORT")
    print(f"'random_k' = picking {args.top_k} at random from the same day\n")
    print(f"  {'feature':<20}{'take':>8}{'days':>7}{'hit':>8}{'random':>9}{'lift':>7}")
    for _, r in res.head(20).iterrows():
        flag = "  ←" if r["lift"] >= 1.5 and r["days"] >= 30 else ""
        print(f"  {r['feature']:<20}{r['direction']:>8}{int(r['days']):>7}"
              f"{r['hit_rate'] * 100:>7.1f}%{r['random_k'] * 100:>8.1f}%"
              f"{r['lift']:>6.2f}x{flag}")

    best = res.iloc[0]
    print(f"\nbest: take the {best['direction']} {args.top_k} by "
          f"{best['feature']} ({best['desc']})")
    print(f"      -> a {args.pump:g}x appeared on {best['hit_rate'] * 100:.1f}% of days "
          f"vs {best['random_k'] * 100:.1f}% picking at random ({best['lift']:.2f}x)")

    fig, ax = plt.subplots(figsize=(11, 6))
    top = res.head(14).iloc[::-1]
    y = np.arange(len(top))
    ax.barh(y - 0.2, top["hit_rate"] * 100, 0.4, label=f"top-{args.top_k} by feature",
            color="#2f855a")
    ax.barh(y + 0.2, top["random_k"] * 100, 0.4, label=f"random {args.top_k}",
            color="#a0aec0")
    ax.set_yticks(y)
    ax.set_yticklabels([f"{r.feature} ({r.direction})" for r in top.itertuples()],
                       fontsize=9)
    ax.set_xlabel(f"% of days a {args.pump:g}x was among the picks")
    ax.set_title(f"Choosing between coins that spiked the same day\n"
                 f"{args.pump:g}x within {args.horizon_days}d, "
                 f"{len(ev):,} spike-days, {ev['day'].nunique()} days")
    ax.legend()
    ax.grid(alpha=0.25, axis="x")
    fig.tight_layout()
    CHART_DIR.mkdir(parents=True, exist_ok=True)
    fig.savefig(CHART_DIR / "daily_ranking.png", dpi=130, bbox_inches="tight")

    print(f"\ncohorts -> {OUT_DIR / 'daily_cohorts.csv'}")
    print(f"chart   -> {CHART_DIR / 'daily_ranking.png'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
