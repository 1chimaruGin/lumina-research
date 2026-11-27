#!/usr/bin/env python3
"""
Limit-order entry, measured from the BARS instead of from summary statistics.

    python entry_honest.py

RETRACTION this replaces. entry_selector.py scored a resting limit using
`worst_pre <= -x` as the fill test and came out at 59% hit rate for a -5% limit
and 90% for -8%. Both are artifacts. `worst_pre` is defined in
live/common.py as the lowest low BEFORE THE PEAK:

    pk = int(np.argmax(sh))
    worst_pre = L[m0:m0+pk+1].min()/en - 1

so it is conditioned on where the peak lands. A token that drops and never
recovers has its peak in the first minutes, which puts `worst_pre` near zero --
it is NOT counted as a fill, even though a resting order would certainly have
been hit. At -5% that hides 75% of real fills, and the hidden ones are the
disasters: median end -5.6%, 97% of them closing negative.

So this recomputes from the 1-minute bars, with the only two honest rules:

  FILL    the first minute whose LOW trades at or below the limit. Nothing
          about the peak is consulted, because a resting order cannot know it.
  RETURN  measured from the fill price to the highest high AFTER THE FILL.
          A peak that happened before the order filled is not ours.

Entry, window and the 24h cut are copied from live/common.py:outcome so the
immediate-entry baseline is identical to everything else in the project.
"""

from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import json
import warnings

import numpy as np
import pandas as pd

from improve_models import wilson
from live.common import AFTER, MIN
from vss import klines
from vss.config import OUT_DIR

warnings.filterwarnings("ignore")
LIMITS = (0.0, 0.01, 0.02, 0.03, 0.05, 0.08)


def key(prefix: str, x: float) -> str:
    """Column name for one limit. Shared by the builder and the report; they
    drifted apart once already (`f_0` written, `f_0.0` read)."""
    return f"{prefix}_0" if x == 0 else f"{prefix}_{x}"


def paths_for(sym: str, spikes: pd.DataFrame) -> list[dict]:
    try:
        d = klines.load("um", sym)
    except Exception:                                           # noqa: BLE001
        return []
    if d is None or d.empty:
        return []
    t = d.ts.to_numpy()
    H = d.high.to_numpy(float); L = d.low.to_numpy(float); C = d.close.to_numpy(float)
    out = []
    for ts in spikes.ts.to_numpy():
        i = int(np.searchsorted(t, ts))
        if i >= len(t) or t[i] != ts:
            continue
        e = i + 1                                   # the entry bar
        if e >= len(t) or t[e] != ts + MIN:
            continue
        en = (H[e] + L[e])/2
        if not np.isfinite(en) or en <= 0:
            continue
        m0 = e + 1                                  # measurement starts here
        j = min(m0 + AFTER, len(t), int(np.searchsorted(t, ts + 2*MIN + AFTER*MIN)))
        if j <= m0:
            continue
        lo, hi, cl = L[m0:j], H[m0:j], C[m0:j]
        r = {"symbol": sym, "ts": int(ts), "now_peak": float(hi.max()/en - 1),
             "now_end": float(cl[-1]/en - 1)}
        for x in LIMITS:
            if x == 0:
                r[key("f", 0)] = 1
                r[key("r", 0)] = r["now_peak"]
                r[key("e", 0)] = r["now_end"]
                r[key("d", 0)] = float(lo.min()/en - 1)
                continue
            px = en*(1 - x)
            k = np.flatnonzero(lo <= px)            # first minute it trades there
            if not len(k):
                r[key("f", x)] = 0
                continue
            f = int(k[0])
            r[key("f", x)] = 1
            # everything AFTER the fill, measured off the price paid
            r[key("r", x)] = float(hi[f:].max()/px - 1)
            r[key("e", x)] = float(cl[-1]/px - 1)
            r[key("d", x)] = float(lo[f:].min()/px - 1)
        out.append(r)
    return out


def main() -> int:
    cache = OUT_DIR / "entry_paths.parquet"
    if cache.exists():
        R = pd.read_parquet(cache)
        print(f"\nreusing {len(R)} rebuilt paths from {cache.name}")
        return report(R)
    P = pd.read_csv(OUT_DIR / "prespike50.csv")
    print(f"\nrecomputing paths for {len(P)} spikes across {P.symbol.nunique()} symbols")
    rows = []
    for k, (sym, g) in enumerate(P.groupby("symbol"), 1):
        rows += paths_for(sym, g)
        if k % 50 == 0:
            print(f"  {k}/{P.symbol.nunique()} symbols, {len(rows)} paths", flush=True)
    R = pd.DataFrame(rows)
    R.to_parquet(OUT_DIR / "entry_paths.parquet")
    return report(R)


def report(R: pd.DataFrame) -> int:
    days = pd.to_datetime(R.ts, unit="ms").dt.date.nunique()
    print(f"\n{len(R)} paths rebuilt over {days} days ({len(R)/days:.1f}/day)\n")

    for tgt in (0.10, 0.20):
        print(f"=== +{tgt:.0%} from the price PAID, measured after the fill ===")
        print(f"  {'entry'  :<12}{'fills/day':>10}{'fill rate':>11}{'hit|fill':>10}"
              f"{'PER SIGNAL':>12}{'wilson(per sig)':>18}{'med ret':>9}{'end<0':>8}")
        base = None
        for x in LIMITS:
            if key("f", x) not in R.columns:
                continue
            f = R[R[key("f", x)] == 1]
            if not len(f):
                continue
            hit = (f[key("r", x)] >= tgt)
            per = float(hit.sum())/len(R)
            lo, hi = wilson(int(hit.sum()), len(R))
            if base is None:
                base = per
            tag = "  <- now" if x == 0 else f"  {(per-base)*100:+5.1f}pp"
            print(f"  {('now' if x==0 else f'-{x:.0%}'):<12}{len(f)/days:>10.2f}"
                  f"{len(f)/len(R):>11.1%}{hit.mean():>10.1%}{per:>12.1%}"
                  f"   [{lo:.1%},{hi:.1%}]".ljust(18)
                  + f"{f[key("r", x)].median()*100:>8.1f}%"
                  f"{(f[key("e", x)] < 0).mean():>7.0%}{tag}")
        print()

    print("=== what you are holding: drawdown below the fill, after filling ===")
    print(f"  {'entry':<12}{'median':>9}{'p10':>9}{'p05':>9}{'worse than -10%':>17}")
    for x in LIMITS:
        if key("f", x) not in R.columns or key("d", x) not in R.columns:
            continue
        f = R[R[key("f", x)] == 1]
        if not len(f):
            continue
        d = f[key("d", x)]
        print(f"  {('now' if x==0 else f'-{x:.0%}'):<12}{d.median()*100:>8.1f}%"
              f"{d.quantile(.10)*100:>8.1f}%{d.quantile(.05)*100:>8.1f}%"
              f"{(d<=-0.10).mean():>16.0%}")
    (OUT_DIR/"entry_honest.json").write_text(json.dumps(
        {"n": len(R), "days": days}, indent=1))
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
