#!/usr/bin/env python3
"""
What actually sets off a spike? Spot, the perp book, or the whole market?

    python spike_cause.py

Prior work closed several doors: exchange announcements cover 0.5% of spikes
and do not separate outcomes, no CEX perp leads another (they fire the same
minute), and big orders mark CALMER moves rather than triggering runs. What was
never tested at minute resolution is SPOT. The only spot features in the model
are `has_spot` (a flag) and `spot_share_24h` (a 24-hour ratio) -- nothing about
sequence, although 68% of spikes have a spot kline history sitting in the store
going back to 2024-08.

Two questions, and the distinction matters:

  CAUSE      descriptive. In the minutes around the perp spike, did spot
             volume go first? Uses bars either side, so it explains but
             cannot trade.
  TRADEABLE  only spot bars at or before the perp spike minute, because entry
             is the bar after it. If spot leads by a minute or more, that is a
             signal; if it leads by zero, it is simultaneous and worthless.

Spot ratio is built the same way as the perp detector's: this minute's volume
over the mean of the ten before it, so "spot spiked" means the same thing on
both sides.
"""

from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import json
import warnings

import numpy as np
import pandas as pd

from improve_models import wilson
from live.common import MIN
from vss import klines
from vss.config import OUT_DIR

warnings.filterwarnings("ignore")
W = 10                     # minutes either side to inspect
SPOT_THR = 10.0            # what counts as "spot spiked"


def ratios(d: pd.DataFrame) -> tuple:
    v = d.volume.to_numpy(float)
    base = pd.Series(v).shift(1).rolling(10, min_periods=10).mean().to_numpy()
    with np.errstate(divide="ignore", invalid="ignore"):
        r = np.where(base > 0, v/base, np.nan)
    return d.ts.to_numpy(), r


def per_symbol(sym: str, g: pd.DataFrame) -> list[dict]:
    try:
        s = klines.load("spot", sym)
    except Exception:                                           # noqa: BLE001
        return []
    if s is None or s.empty:
        return []
    st, sr = ratios(s)
    sv = s.volume.to_numpy(float)
    out = []
    for ts in g.ts.to_numpy():
        i = int(np.searchsorted(st, ts))
        if i >= len(st) or st[i] != ts or i < W + 11:
            continue
        win = sr[i-W:i+W+1]                      # offsets -W .. +W
        if np.all(~np.isfinite(win)):
            continue
        hit = np.flatnonzero(np.nan_to_num(win) >= SPOT_THR)
        first = int(hit[0]) - W if len(hit) else None
        # causal slice: spot at or before the perp spike minute only
        pre = sr[i-W:i+1]
        hp = np.flatnonzero(np.nan_to_num(pre) >= SPOT_THR)
        out.append({"symbol": sym, "ts": int(ts),
                    "spot_r_at": float(sr[i]) if np.isfinite(sr[i]) else np.nan,
                    "spot_first": first,
                    "spot_pre": (int(hp[0]) - W) if len(hp) else None,
                    "spot_qv_at": float(sv[i]*s.close.to_numpy(float)[i])})
    return out


def main() -> int:
    P = pd.read_csv(OUT_DIR / "prespike50.csv")
    P["peak"] = P.max_gain.clip(lower=0.0)
    rows = []
    syms = sorted(P.symbol.unique())
    for k, sym in enumerate(syms, 1):
        rows += per_symbol(sym, P[P.symbol == sym])
        if k % 100 == 0:
            print(f"  {k}/{len(syms)} symbols, {len(rows)} matched", flush=True)
    S = pd.DataFrame(rows)
    D = P.merge(S, on=["symbol", "ts"], how="inner")
    D.to_parquet(OUT_DIR / "spike_cause.parquet")
    print(f"\n{len(D)} spikes with spot bars either side "
          f"({len(D)/len(P):.0%} of all spikes)\n")

    print("=== CAUSE: when did spot first spike, relative to the perp minute? ===")
    f = D.spot_first.dropna()
    print(f"  spot spiked at all within +-{W}m: {len(f)}/{len(D)} = {len(f)/len(D):.0%}")
    if len(f):
        print(f"  {'offset':<12}{'n':>6}{'share of those':>16}")
        for lo, hi, name in ((-W, -2, f"leads by 2..{W}m"), (-1, -1, "leads by 1m"),
                             (0, 0, "SAME minute"), (1, 1, "lags by 1m"),
                             (2, W, f"lags by 2..{W}m")):
            n = int(((f >= lo) & (f <= hi)).sum())
            print(f"  {name:<12}{n:>6}{n/len(f):>15.0%}")
        print(f"  median offset: {f.median():+.0f} minutes")
    print()

    print("=== TRADEABLE: spot spiking AT OR BEFORE the perp minute ===")
    D["lead"] = D.spot_pre.notna() & (D.spot_pre <= -1)
    D["sim"] = D.spot_pre.notna() & (D.spot_pre == 0)
    print(f"  spot led by >=1 minute: {D.lead.mean():.1%} of spikes")
    print(f"  spot fired the same minute: {D.sim.mean():.1%}")
    print()
    print(f"  {'group':<28}{'n':>6}{'med peak':>10}{'>=10%':>8}{'>=20%':>8}   wilson(>=10%)")
    for name, m in (("spot led by >=1m", D.lead),
                    ("spot same minute", D.sim),
                    ("spot quiet", ~(D.lead | D.sim))):
        g = D[m]
        if len(g) < 20:
            continue
        k = int((g.peak >= 0.10).sum()); lo, hi = wilson(k, len(g))
        print(f"  {name:<28}{len(g):>6}{g.peak.median()*100:>9.1f}%"
              f"{(g.peak>=.10).mean()*100:>7.1f}%{(g.peak>=.20).mean()*100:>7.1f}%"
              f"   [{lo:.0%},{hi:.0%}]")
    print()

    # same_min is derived in live/model.py:training_rows, not stored in the csv
    P = P.sort_values("ts")
    P["same_min"] = P.ts.map(P.groupby("ts").size()).astype(float)
    tsv = P.ts.to_numpy()
    P["same_5min"] = (np.searchsorted(tsv, tsv, side="right")
                      - np.searchsorted(tsv, tsv - 300_000, side="left")).astype(float)
    print("=== is it the market, or this token? ===")
    print(f"  {'cluster size (same minute)':<28}{'n':>6}{'med peak':>10}{'>=10%':>8}")
    for lo, hi, name in ((1, 1, "alone that minute"), (2, 3, "2-3 together"),
                         (4, 10, "4-10 together"), (11, 10_000, "11+ together")):
        g = P[(P.same_min >= lo) & (P.same_min <= hi)]
        if len(g) < 20:
            continue
        print(f"  {name:<28}{len(g):>6}{g.peak.median()*100:>9.1f}%{(g.peak>=.10).mean()*100:>7.1f}%")
    print()
    print(f"  {'cluster size (5-minute)':<28}{'n':>6}{'med peak':>10}{'>=10%':>8}")
    for lo, hi, name in ((1, 1, "alone"), (2, 4, "2-4 together"),
                         (5, 12, "5-12 together"), (13, 10_000, "13+ together")):
        g = P[(P.same_5min >= lo) & (P.same_5min <= hi)]
        if len(g) < 20:
            continue
        print(f"  {name:<28}{len(g):>6}{g.peak.median()*100:>9.1f}%{(g.peak>=.10).mean()*100:>7.1f}%")
    print()
    print("=== how much of the move is the market? BTC at the same time ===")
    print(f"  {'btc 1h move':<28}{'n':>6}{'med peak':>10}{'>=10%':>8}")
    for lo, hi, name in ((-9, -0.01, "btc down >1%"), (-0.01, 0.01, "btc flat"),
                         (0.01, 9, "btc up >1%")):
        g = P[(P.btc_ret_1h > lo) & (P.btc_ret_1h <= hi)]
        if len(g) < 20:
            continue
        print(f"  {name:<28}{len(g):>6}{g.peak.median()*100:>9.1f}%{(g.peak>=.10).mean()*100:>7.1f}%")
    print()
    (OUT_DIR/"spike_cause.json").write_text(json.dumps(
        {"n": len(D), "lead": float(D.lead.mean()), "sim": float(D.sim.mean())}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
