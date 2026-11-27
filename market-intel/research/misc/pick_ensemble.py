#!/usr/bin/env python3
"""
Live picker using the COUNT ensemble — the only validated selector here.

    python pick_ensemble.py                    # today
    python pick_ensemble.py --date 2026-07-01  # replay a past day
    python pick_ensemble.py --review 60        # forward-replay the last N days

WHY COUNTING. Six attempts at combining features by rank-averaging all produced
something WORSE than the best single feature in the blend, because averaging
lets a strong condition be diluted by weak ones. Counting how many conditions
fire only ever adds evidence, and it was the first method to beat the best
single feature:

    +/-20% / 14d      base 29.4%    >=4 fire 38.0%    >=6 fire 43.4%
    +/-30% /  7d      base  9.5%    >=4 fire 17.0%    >=6 fire 24.2%

Positive in 7 of 7 quarters at both settings, with thresholds taken from PAST
data only.

WHAT IT PREDICTS, precisely: P(+X% is touched before -X% within N days),
counted over every event including the ones that never move. It is NOT a
"super pump" detector — at +/-20%/14d the best bucket is 43%, not 90%. On 10x
leverage a +/-20% price move is +/-200% on capital, which is why that setting is
the practically relevant one.

Thresholds are computed WITHIN THE DAY'S COHORT, which is legitimate: at
decision time you can see every coin that spiked today. Using full-sample
deciles instead inflates results by 2-4pp — measured, not assumed.
"""

from __future__ import annotations

import argparse
import sys
from datetime import timedelta
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from vss import klines, metrics                           # noqa: E402
from vss.config import OUT_DIR                            # noqa: E402

# 15 conditions: feature -> which tail counts as evidence.
# Every one survived both-halves validation in the end-to-end sweep.
CONDITIONS = {
    "rvol_1d": "hi",                 # realised volatility
    "px_range_in_cluster": "hi",     # price range across the spike cluster
    "ret_prior_7d": "hi",            # 7-day momentum
    "ret_since_first_spike": "hi",   # move since the cluster began
    "ret_day": "hi",                 # move so far today
    "spike_qv": "hi",                # dollars in the spike bar
    "global_acct_ratio": "hi",       # retail crowded long
    "px_vs_spike_vwap": "hi",        # price vs the spikes' VWAP
    "n_spikes_7d": "hi",             # cluster density
    "drawdown_30d": "lo",            # far below the 30d high
    "age_days": "lo",                # newly listed
    "base_qv": "lo",                 # thin normal liquidity
    "mcap_proxy": "lo",              # small
    "oi_usd": "lo",                  # small open interest
    "range_pos_30d": "lo",           # low in the 30d range
}

# Measured hit rates by count, expanding thresholds, 7/7 quarters positive.
HIT_TABLE = {
    "+/-20% / 14d": {"base": 29.4, 3: 37.3, 4: 38.0, 5: 39.1, 6: 43.4},
    "+/-30% /  7d": {"base": 9.5, 3: 15.6, 4: 17.0, 5: 20.1, 6: 24.2},
}


def cohort_for_day(day: pd.Timestamp, market: str, t1: float, t5: float,
                   ma_n: int, min_qv: float, symbols: list[str]) -> pd.DataFrame:
    """Every coin that spiked on `day`, with all 15 features at the spike bar."""
    d0 = day.tz_localize("UTC") if day.tzinfo is None else day.tz_convert("UTC")
    rows = []
    for sym in symbols:
        df = klines.load(market, sym)
        if len(df) < 40 * 1440:
            continue
        dt = pd.to_datetime(df["ts"], unit="ms", utc=True)
        mask = (dt >= d0) & (dt < d0 + timedelta(days=1))
        if not mask.any():
            continue

        v = df["volume"].astype(float)
        qv = df["quote_volume"].astype(float)
        c = df["close"].astype(float)
        h = df["high"].astype(float)
        lo = df["low"].astype(float)

        prev = v.shift(1)
        ma = v.shift(1).rolling(ma_n, min_periods=ma_n).mean()
        r5 = v / prev.where(prev > 0)
        r1 = v / ma.where(ma > 0)
        hit = ((r5 >= t5) & (r1 >= t1) & (qv >= min_qv)).fillna(False) & mask
        if not hit.any():
            continue
        idx = np.flatnonzero(hit.to_numpy())
        big = idx[np.argmax(r1.to_numpy()[idx])]

        # cluster: prior spikes of this symbol in the last 7 days
        allhit = ((r5 >= t5) & (r1 >= t1) & (qv >= min_qv)).fillna(False)
        aidx = np.flatnonzero(allhit.to_numpy())
        ts_all = df["ts"].to_numpy()
        t_now = ts_all[big]
        prior = aidx[(ts_all[aidx] >= t_now - 7 * 86_400_000) & (ts_all[aidx] < t_now)]

        high30 = h.shift(1).rolling(30 * 1440, min_periods=1440).max()
        low30 = lo.shift(1).rolling(30 * 1440, min_periods=1440).min()
        rng30 = (high30 - low30).replace(0, np.nan)
        rvol = np.log(c / c.shift(1)).rolling(1440, min_periods=240).std().shift(1)
        ret7 = c.shift(1) / c.shift(1 + 7 * 1440) - 1.0
        day_start = int(np.flatnonzero(mask.to_numpy())[0])

        px = c.to_numpy()
        if len(prior):
            w = qv.to_numpy()[prior]
            p = px[prior]
            vwap = float((p * w).sum() / w.sum()) if w.sum() > 0 else np.nan
            rec_extra = {
                "n_spikes_7d": len(prior),
                "px_vs_spike_vwap": float(px[big] / vwap) if vwap and vwap > 0 else np.nan,
                "px_range_in_cluster": (float(p.max() / p.min() - 1.0)
                                        if p.min() > 0 else np.nan),
                "ret_since_first_spike": (float(px[big] / p[0] - 1.0)
                                          if p[0] > 0 else np.nan),
            }
        else:
            rec_extra = {"n_spikes_7d": 0, "px_vs_spike_vwap": np.nan,
                         "px_range_in_cluster": np.nan,
                         "ret_since_first_spike": np.nan}

        m = metrics.load(market, sym)
        oi_usd = gar = np.nan
        if not m.empty:
            j = int(np.searchsorted(m["ts"].to_numpy(), t_now, side="right")) - 1
            if j >= 0:
                oi_usd = float(m["oi_usd"].iat[j])
                gar = float(m["global_acct_ratio"].iat[j])

        rows.append({
            "symbol": sym,
            "ts": int(t_now),
            "spike_time": pd.to_datetime(t_now, unit="ms", utc=True),
            "price": float(px[big]),
            "ma_ratio": float(r1.iat[big]),
            "spike_qv": float(qv.iat[big]),
            "base_qv": float(qv.shift(1).rolling(ma_n).mean().iat[big]),
            "rvol_1d": float(rvol.iat[big]) if np.isfinite(rvol.iat[big]) else np.nan,
            "ret_prior_7d": float(ret7.iat[big]) if np.isfinite(ret7.iat[big]) else np.nan,
            "ret_day": (float(px[big] / px[day_start] - 1.0)
                        if px[day_start] > 0 else 0.0),
            "drawdown_30d": (float(px[big] / high30.iat[big] - 1.0)
                             if np.isfinite(high30.iat[big]) and high30.iat[big] > 0 else np.nan),
            "range_pos_30d": (float((px[big] - low30.iat[big]) / rng30.iat[big])
                              if np.isfinite(rng30.iat[big]) else np.nan),
            "age_days": big / 1440.0,
            "mcap_proxy": float(px[big] * qv.to_numpy()[max(0, big - 1440):big + 1].sum()),
            "oi_usd": oi_usd,
            "global_acct_ratio": gar,
            **rec_extra,
        })
    return pd.DataFrame(rows)


def score(cohort: pd.DataFrame) -> pd.DataFrame:
    """Count firing conditions using WITHIN-DAY ranks."""
    out = cohort.copy()
    fired = {}
    total = pd.Series(0, index=out.index)
    for f, side in CONDITIONS.items():
        if f not in out.columns or out[f].isna().all():
            fired[f] = pd.Series(False, index=out.index)
            continue
        q = out[f].rank(pct=True)
        m = (q >= 0.90) if side == "hi" else (q <= 0.10)
        m = m.fillna(False)
        fired[f] = m
        total = total + m.astype(int)
    out["n_fire"] = total
    out["fired"] = [", ".join(k for k, v in fired.items() if v.iloc[i])
                    for i in range(len(out))]
    return out.sort_values("n_fire", ascending=False)


def _outcome(sym: str, ts: int, barrier: float, days: int):
    d = klines.load("um", sym)
    TS = d["ts"].to_numpy()
    i = int(np.searchsorted(TS, ts)); e = i + 1
    H = days * 1440
    if e + H >= len(d):
        return None
    en = d["open"].to_numpy()[e]
    if not np.isfinite(en) or en <= 0:
        return None
    hi = d["high"].to_numpy()[e:e + H]; lo = d["low"].to_numpy()[e:e + H]
    iu = np.argmax(hi >= en * (1 + barrier)) if (hi >= en * (1 + barrier)).any() else 10 ** 9
    il = np.argmax(lo <= en * (1 - barrier)) if (lo <= en * (1 - barrier)).any() else 10 ** 9
    return 1 if iu < il else 0


def review(args, syms) -> int:
    """Replay past days with the live picker and score every pick honestly."""
    last = max(pd.to_datetime(klines.load(args.market, s)["ts"].iloc[-1],
                              unit="ms", utc=True) for s in syms[:20])
    rows = []
    for k in range(args.review, 0, -1):
        day = (last - timedelta(days=k)).normalize()
        cohort = cohort_for_day(day, args.market, args.t1, args.t5,
                                args.ma_n, args.min_qv, syms)
        if cohort.empty or len(cohort) < 10:
            continue
        ranked = score(cohort)
        for _, r in ranked.iterrows():
            y = _outcome(r["symbol"], int(r["ts"]), args.barrier, args.days_fwd)
            if y is None:
                continue
            rows.append({"day": day, "symbol": r["symbol"],
                         "n_fire": int(r["n_fire"]), "Y": y})
        print(f"  {day:%Y-%m-%d}  cohort {len(cohort):>3}  "
              f"max fires {int(ranked['n_fire'].max())}", flush=True)
    if not rows:
        print("no reviewable days")
        return 0
    R = pd.DataFrame(rows)
    R.to_csv(OUT_DIR / "ensemble_review.csv", index=False)
    base = R["Y"].mean() * 100
    print(f"\nFORWARD REPLAY  +/-{args.barrier:.0%} / {args.days_fwd}d   "
          f"{R['day'].nunique()} days, {len(R)} events")
    print(f"{'fires >=':<10}{'n':>7}{'up-first%':>12}{'lift':>8}")
    for k in range(0, 8):
        m = R["n_fire"] >= k
        if m.sum() < 30:
            continue
        s = R.loc[m, "Y"].mean() * 100
        print(f"{'>=' + str(k):<10}{int(m.sum()):>7}{s:>11.2f}%{s/max(base,1e-9):>7.2f}x")
    print(f"\nbaseline (all cohort members): {base:.2f}%")
    print(f"-> {OUT_DIR / 'ensemble_review.csv'}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--market", default="um")
    ap.add_argument("--date")
    ap.add_argument("--top-k", type=int, default=5)
    ap.add_argument("--min-fire", type=int, default=4,
                    help="only name coins with at least this many conditions")
    ap.add_argument("--t1", type=float, default=50.0)
    ap.add_argument("--t5", type=float, default=150.0)
    ap.add_argument("--ma-n", type=int, default=10)
    ap.add_argument("--min-qv", type=float, default=5_000.0)
    ap.add_argument("--symbols")
    ap.add_argument("--review", type=int, metavar="N",
                    help="replay the last N days and score every pick")
    ap.add_argument("--barrier", type=float, default=0.20)
    ap.add_argument("--days-fwd", type=int, default=14)
    args = ap.parse_args()

    syms = ([s.strip().upper() for s in args.symbols.split(",")]
            if args.symbols else klines.stored_symbols(args.market))
    if not syms:
        sys.exit("no stored data")

    if args.review:
        return review(args, syms)

    if args.date:
        day = pd.Timestamp(args.date)
    else:
        last = max(pd.to_datetime(klines.load(args.market, s)["ts"].iloc[-1],
                                  unit="ms", utc=True) for s in syms[:20])
        day = last.normalize()

    cohort = cohort_for_day(day, args.market, args.t1, args.t5,
                            args.ma_n, args.min_qv, syms)
    if cohort.empty:
        print(f"{day:%Y-%m-%d}: no spikes")
        return 0
    ranked = score(cohort)
    ranked.to_csv(OUT_DIR / "ensemble_today.csv", index=False)

    print(f"\n{'=' * 76}")
    print(f"{day:%Y-%m-%d}   {len(cohort)} coins spiked   "
          f"(1m>={args.t1:g}x AND 5m>={args.t5:g}x)")
    print(f"{'=' * 76}")

    picks = ranked[ranked["n_fire"] >= args.min_fire].head(args.top_k)
    if picks.empty:
        print(f"\nNo coin fires {args.min_fire}+ conditions today.")
        print("That is a valid output — the ensemble is meant to stay quiet on "
              "days with no candidate.")
        best = int(ranked['n_fire'].max())
        print(f"(highest today: {best} conditions)")
        return 0

    print(f"\n{len(picks)} coin(s) firing >= {args.min_fire} of "
          f"{len(CONDITIONS)} conditions:\n")
    for i, (_, r) in enumerate(picks.iterrows(), 1):
        print(f"  {i}. {r['symbol']:<14} ${r['price']:<12.8g} "
              f"spike {r['spike_time']:%H:%M}   "
              f"**{int(r['n_fire'])}/{len(CONDITIONS)} conditions**")
        print(f"     {r['fired']}")
        print()

    print("  Measured hit rates for this count (expanding thresholds, "
          "7/7 quarters positive):")
    for setting, tbl in HIT_TABLE.items():
        n = int(picks['n_fire'].max())
        k = max([x for x in tbl if isinstance(x, int) and x <= n], default=None)
        val = tbl.get(k)
        if val:
            print(f"    {setting}   base {tbl['base']:.1f}%  ->  "
                  f"{val:.1f}% at >={k} conditions")
    print("\n  This predicts +X% BEFORE -X%, not a super-pump. Best measured "
          "bucket is 43%,\n  not 90%. Size accordingly.")
    print(f"\n  full cohort -> {OUT_DIR / 'ensemble_today.csv'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
