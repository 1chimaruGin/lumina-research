#!/usr/bin/env python3
"""
After the spike: how fast would you have to react, and is the giveback gradual
enough that a slower data source could still help?

    python post_spike.py

The exit is the known bottleneck -- 124 rules tested, none converts, oracle exit
+11.81% against ~0.0% achieved. The open question is whether a NEW data source
could crack it, and the thing that decides that before any of it gets built is
TIMING. Reacting to an on-chain event means a lag: the transaction has to be
mined and read, call it one to a few minutes. So:

  if the peak is a sharp wick, nothing with minutes of lag can ever help and
  the whole idea is dead on arrival.

  if the move rolls over across hours, then a signal arriving ten minutes late
  is still early, and the question becomes an empirical one about whether
  on-chain flow carries information.

So this measures the SHAPE of the decay, not another exit rule. Three things:
when the peak lands, how much is still left N minutes after it, and how much of
the eventual giveback has happened by then.
"""

from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import json
import warnings

import numpy as np
import pandas as pd

from live.common import AFTER, MIN
from vss import klines
from vss.config import OUT_DIR

warnings.filterwarnings("ignore")
LAGS = (1, 2, 5, 10, 15, 30, 60, 120)


def paths(sym: str, g: pd.DataFrame) -> list[dict]:
    try:
        d = klines.load("um", sym)
    except Exception:                                           # noqa: BLE001
        return []
    if d is None or d.empty:
        return []
    t = d.ts.to_numpy()
    H = d.high.to_numpy(float); L = d.low.to_numpy(float); C = d.close.to_numpy(float)
    out = []
    for ts in g.ts.to_numpy():
        i = int(np.searchsorted(t, ts))
        if i >= len(t) or t[i] != ts:
            continue
        e = i + 1
        if e >= len(t) or t[e] != ts + MIN:
            continue
        en = (H[e] + L[e])/2
        if not np.isfinite(en) or en <= 0:
            continue
        m0 = e + 1
        j = min(m0 + AFTER, len(t), int(np.searchsorted(t, ts + 2*MIN + AFTER*MIN)))
        if j - m0 < AFTER - 5:            # only complete windows
            continue
        hi, cl = H[m0:j], C[m0:j]
        pk = int(np.argmax(hi))
        peak = hi[pk]/en - 1
        if peak < 0.05:                   # only moves worth exiting well
            continue
        r = {"symbol": sym, "ts": int(ts), "peak": float(peak), "t_peak": pk + 1,
             "end": float(cl[-1]/en - 1)}
        for L_ in LAGS:
            k = min(pk + L_, len(cl) - 1)
            r[f"c{L_}"] = float(cl[k]/en - 1)        # still held, L minutes after peak
        out.append(r)
    return out


def main() -> int:
    P = pd.read_csv(OUT_DIR / "prespike50.csv")
    rows = []
    syms = sorted(P.symbol.unique())
    for k, s in enumerate(syms, 1):
        rows += paths(s, P[P.symbol == s])
        if k % 120 == 0:
            print(f"  {k}/{len(syms)} symbols, {len(rows)} moves", flush=True)
    R = pd.DataFrame(rows)
    R.to_parquet(OUT_DIR / "post_spike.parquet")
    print(f"\n{len(R)} completed moves that peaked at +5% or better\n")

    print("=== when does the peak land? ===")
    for q in (.10, .25, .50, .75, .90):
        print(f"  p{int(q*100):<3} {R.t_peak.quantile(q):>7.0f} min after entry")
    print(f"  share peaking within 10 min: {(R.t_peak <= 10).mean():.1%}"
          f"   within 60 min: {(R.t_peak <= 60).mean():.1%}")
    print()

    print("=== how much of the peak survives N minutes past it? ===")
    print(f"  {'lag':<8}{'median kept':>13}{'mean kept':>11}{'>=half kept':>13}{'still >=+5%':>13}")
    for L_ in LAGS:
        kept = R[f"c{L_}"]/R.peak
        print(f"  +{L_:<7}{kept.median():>12.0%}{kept.mean():>11.0%}"
              f"{(kept >= 0.5).mean():>12.0%}{(R[f'c{L_}'] >= 0.05).mean():>12.0%}")
    print()
    print("=== the oracle gap this would be competing for ===")
    print(f"  exit exactly at the peak : {R.peak.mean()*100:>6.2f}% mean")
    print(f"  hold to the 24h close    : {R.end.mean()*100:>6.2f}% mean")
    print(f"  exit 10 min after peak   : {R.c10.mean()*100:>6.2f}% mean")
    print(f"  exit 60 min after peak   : {R.c60.mean()*100:>6.2f}% mean")
    (OUT_DIR/"post_spike.json").write_text(json.dumps(
        {"n": len(R), "t_peak_med": float(R.t_peak.median())}, indent=1))
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
