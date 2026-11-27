#!/usr/bin/env python3
"""
Build out/band_timing.json for band_timing_page.py from the 24-month Binance
spike set (out/backfill_scored.parquet).

    python research/pages/band_timing_data.py

Bands are within-month percentile of the causal score (rank inside the calendar
month), the same pool definition the agent uses. Two outcome readings per bucket:

  bracket  the shipped +15/-15 first-touch race inside 24h, fee charged
           (win15, ev15, se15) and the +10/-5 race's EV (ev10);
  user     the user's own win / draw / loss reading of the +10/-5 race:
           WIN  = +10% reached before the path fell 5% below entry,
           DRAW = neither +10% nor -5% touched inside 24h,
           LOSS = everything else (-5% touched before +10%).
           A same-bar touch of both counts as a loss (conservative tie rule).

Buckets: weekday/weekend, day of week, hour (UTC), four UTC sessions,
day x hour, ISO week. big = share that reached +20% inside 24h.
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))

import json
import numpy as np
import pandas as pd
from vss.config import OUT_DIR

FEE = 0.0008                      # taker in + taker out, Binance USDT perps
BANDS = [("0.85-0.89", 0.85, 0.90), ("0.90-0.94", 0.90, 0.95), ("0.95-1.00", 0.95, 1.01)]
SESSIONS = [("Asia 00-07", 0, 8), ("Europe 08-13", 8, 14), ("US 14-21", 14, 22), ("Late 22-23", 22, 24)]


def payoff(res, up, dn, end_ret):
    return np.select([res == "win", res == "stop"], [up - FEE, -dn - FEE], end_ret - FEE)


def agg(g: pd.DataFrame) -> dict:
    e = g.pay15; n = len(g)
    w = float((g.res10 == "win").mean()); dr = float((g.res10 == "timeout").mean()); l = float((g.res10 == "stop").mean())
    return {"n": float(n), "win15": float((g.res15 == "win").mean()), "ev15": float(e.mean()),
            "se15": float(e.std(ddof=1) / np.sqrt(n)) if n > 1 else 0.0,
            "win10": float((g.res10 == "win").mean()), "ev10": float(g.pay10.mean()),
            "big": float((g.peak24 >= 0.20).mean()),
            "user_win": w, "user_draw": dr, "user_loss": l,
            "user_se": float(np.sqrt(w * (1 - w) / n)) if n else 0.0}


def main() -> int:
    S = pd.read_parquet(OUT_DIR / "backfill_scored.parquet")
    S = S[S.res15.notna() & S.score.notna()].copy()
    t = pd.to_datetime(S.ts, unit="ms", utc=True)
    S["month"] = t.dt.strftime("%Y-%m")
    S["pct_period"] = S.groupby("month").score.rank(pct=True)
    S["dow"] = t.dt.dayofweek; S["hour"] = t.dt.hour
    S["week"] = (t - pd.to_timedelta(t.dt.dayofweek, unit="D")).dt.strftime("%Y-%m-%d")
    S["pay15"] = payoff(S.res15, 0.15, 0.15, S.end_ret)
    S["pay10"] = payoff(S.res10, 0.10, 0.05, S.end_ret)
    out = {}
    for name, lo, hi in BANDS:
        d = S[(S.pct_period >= lo) & (S.pct_period < hi)]
        b = {"n": int(len(d)), "weeks": int(d.week.nunique())}
        b["weekend"] = {"weekday": agg(d[d.dow < 5]), "weekend": agg(d[d.dow >= 5])}
        b["dow"] = [{"dow": int(k), **agg(g)} for k, g in d.groupby("dow")]
        b["hour"] = [{"hour": int(k), **agg(g)} for k, g in d.groupby("hour")]
        b["heat"] = [{"dow": int(k[0]), "hour": int(k[1]), **agg(g)} for k, g in d.groupby(["dow", "hour"])]
        b["week"] = [{"week": k, **agg(g)} for k, g in d.groupby("week")]
        b["session"] = [{"session": s, **agg(d[(d.hour >= a) & (d.hour < z)])} for s, a, z in SESSIONS]
        out[name] = b
        wk, we = b["weekend"]["weekday"], b["weekend"]["weekend"]
        print(f'{name}: n={b["n"]}  weekday W/D/L {wk["user_win"]*100:.0f}/{wk["user_draw"]*100:.0f}/{wk["user_loss"]*100:.0f}% (n={int(wk["n"])})'
              f'  weekend W/D/L {we["user_win"]*100:.0f}/{we["user_draw"]*100:.0f}/{we["user_loss"]*100:.0f}% (n={int(we["n"])})')
    (OUT_DIR / "band_timing.json").write_text(json.dumps(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
