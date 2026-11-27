#!/usr/bin/env python3
"""
§4.20 regime switch and §4.21 two-sided breakout -- trading the move without calling the side at entry.

    python research/selection/side_free.py

Rows: pool A of out/direction_rows.parquet (§4.19: walk-forward size-model score, within-month pct >= 0.85,
races recomputed from bars). Paths: the 1440 one-minute bars after the entry bar, relative to the entry mid,
cached in out/side_free_paths.npz. Dev 2025-03 -> 2026-09 decides; Oct 1 -> Nov 11 2026 is reported only
(already seen in §4.19). Kill criteria: RESEARCH.md §4.20 / §4.21.
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import json

import numpy as np
import pandas as pd

from live.common import MIN
from vss import klines
from vss.config import OUT_DIR

FEE, TP, SL, WIN, SLIP = 0.0008, 0.15, 0.15, 1440, 0.0010
DAY = 86_400_000
DEV0, DEV1, HOLD1 = "2025-03", pd.Timestamp("2026-10-01", tz="UTC"), pd.Timestamp("2026-11-11", tz="UTC")


def paths(P: pd.DataFrame):
    f = OUT_DIR / "side_free_paths.npz"
    if f.exists():
        z = np.load(f)
        if len(z["key"]) == len(P) and (z["key"] == P.ts.to_numpy()).all():
            return z["H"], z["L"], z["C"]
    H = np.full((len(P), WIN), np.nan, np.float32); L = H.copy(); C = H.copy()
    for sym, g in P.groupby("symbol"):
        d = klines.load("um", sym)
        t = d.ts.to_numpy(); h = d.high.to_numpy(float); l = d.low.to_numpy(float); c = d.close.to_numpy(float)
        for idx, ts in zip(g.index, g.ts):
            i = int(np.searchsorted(t, ts)); j0 = i + 2
            e = (h[i+1] + l[i+1])/2
            H[idx] = h[j0:j0+WIN]/e - 1; L[idx] = l[j0:j0+WIN]/e - 1; C[idx] = c[j0:j0+WIN]/e - 1
    np.savez_compressed(f, H=H, L=L, C=C, key=P.ts.to_numpy())
    return H, L, C


def bracket(h, l, c, side: int, tp=TP, sl=SL) -> tuple[float, int]:
    """Payoff (before fees) and exit bar of a +-bracket on a path relative to the fill; side +1 long, -1 short."""
    if side > 0:
        hit_t, hit_s = h >= tp, l <= -sl
    else:
        hit_t, hit_s = l <= -tp, h >= sl
    ft = int(np.argmax(hit_t)) if hit_t.any() else len(h)
    fs = int(np.argmax(hit_s)) if hit_s.any() else len(h)
    if fs <= ft and fs < len(h):
        return -sl, fs
    if ft < len(h):
        return tp, ft
    return side*c[-1], len(h) - 1


def trail(h, l, c, side: int, w=0.15, sl=SL) -> float:
    """15% trail from the running best, initial stop -sl, timeout at the window end."""
    best = 0.0
    for j in range(len(h)):
        hi, lo = (h[j], l[j]) if side > 0 else (-l[j], -h[j])
        stop = max(-sl, best - w)
        if lo <= stop:
            return stop
        best = max(best, hi)
    return side*c[-1]


def regime(P: pd.DataFrame, W: int) -> np.ndarray:
    """+1 long / -1 short for each row from pool rows resolved before it inside W days."""
    side = np.ones(len(P))
    ts, res, pay = P.ts.to_numpy(), P.res_ts.to_numpy(), P.long.to_numpy()
    for k in range(len(P)):
        m = (res < ts[k]) & (ts >= ts[k] - W*DAY)
        if m.sum() >= 10 and pay[m].mean() < 0:
            side[k] = -1
    return side


def breakout(H, L, C, k: float, use_trail=False) -> tuple[np.ndarray, np.ndarray]:
    """Per-spike payoff (0 when nothing triggers) and filled flag."""
    out = np.zeros(len(H)); filled = np.zeros(len(H), bool)
    for r in range(len(H)):
        h, l, c = H[r], L[r], C[r]
        up, dn = h >= k, l <= -k
        fu = int(np.argmax(up)) if up.any() else WIN
        fd = int(np.argmax(dn)) if dn.any() else WIN
        if fu == WIN and fd == WIN:
            continue
        filled[r] = True
        if fu == fd:                                   # both triggers in one bar: count as a full stop
            out[r] = -SL - FEE; continue
        side, j = (1, fu) if fu < fd else (-1, fd)
        fill = (1 + k + SLIP) if side > 0 else (1 - k - SLIP)
        hh, ll, cc = (H[r, j:]+1)/fill - 1, (L[r, j:]+1)/fill - 1, (C[r, j:]+1)/fill - 1
        # the fill bar itself: only what happens after the trigger counts; be conservative and let it
        # count against us (its adverse extreme can stop us, its favourable extreme cannot pay us)
        if side > 0: hh[0] = min(hh[0], 0.0)
        else: ll[0] = max(ll[0], 0.0)
        p = trail(hh, ll, cc, side) if use_trail else bracket(hh, ll, cc, side)[0]
        out[r] = p - FEE
    return out, filled


def boot(x, day, n=2000, seed=0):
    rng = np.random.default_rng(seed)
    days = np.unique(day); idx = {d: np.flatnonzero(day == d) for d in days}
    ms = [np.concatenate([x[idx[d]] for d in rng.choice(days, len(days))]).mean() for _ in range(n)]
    return np.percentile(ms, [2.5, 97.5])


def judge(P: pd.DataFrame, arm: np.ndarray, name: str, base="long") -> dict:
    S = P.assign(A=arm); S["day"] = S.ts // DAY
    lo, hi = boot(S.A.to_numpy(), S.day.to_numpy())
    d = (S.A - S[base]).to_numpy(); dlo, dhi = boot(d, S.day.to_numpy())
    m = S.groupby("month").A.mean(); y = S.groupby(S.month.str[:4]).A.mean()
    passed = bool(d.mean() >= 0.005 and dlo > 0 and lo > 0 and (y > 0).all() and (m > 0).mean() >= 0.6)
    print(f"  {name:<28} EV {S.A.mean()*100:+.2f}% [{lo*100:+.2f},{hi*100:+.2f}]  vs L {d.mean()*100:+.2f}pp [{dlo*100:+.2f},{dhi*100:+.2f}]"
          f"  months+ {(m > 0).sum()}/{len(m)}  " + " ".join(f"{k} {v*100:+.2f}%" for k, v in y.items()) + ("   PASS" if passed else ""))
    return {"ev": float(S.A.mean()), "lo": float(lo), "hi": float(hi), "vsL": float(d.mean()), "vsL_lo": float(dlo),
            "months_pos": int((m > 0).sum()), "months": int(len(m)), "years": {k: float(v) for k, v in y.items()}, "pass": passed}


def main() -> int:
    R = pd.read_parquet(OUT_DIR / "direction_rows.parquet")
    P = R[(R.pct_m >= 0.85) & R.lres.notna() & (R.month >= DEV0)].sort_values("ts").reset_index(drop=True)
    t = pd.to_datetime(P.ts, unit="ms", utc=True)
    P = P[t < HOLD1].reset_index(drop=True)
    H, L, C = paths(P)
    # resolution time of the long race: first touch of +-15% or the window end
    res = np.empty(len(P))
    for r in range(len(P)):
        _, j = bracket(H[r], L[r], C[r], 1)
        res[r] = P.ts[r] + (2 + j + 1)*MIN
    P["res_ts"] = res
    t = pd.to_datetime(P.ts, unit="ms", utc=True)
    dev, hold = (t < DEV1).to_numpy(), (t >= DEV1).to_numpy()
    out = {}
    for lab, msk in (("DEVELOPMENT 2025-03 -> 2026-09 (decides)", dev), ("Oct 1 -> Nov 11 2026 (reported, not blind)", hold)):
        Q = P[msk].reset_index(drop=True); h, l, c = H[msk], L[msk], C[msk]
        print(f"\n=== {lab}: {len(Q):,} pool-A spikes over {Q.ts.floordiv(DAY).nunique()} days ===")
        res_ = {"L": judge(Q, Q.long.to_numpy(), "L always long"), "S": judge(Q, Q.short.to_numpy(), "S always short")}
        print("  -- §4.20 regime switch")
        for W in (14, 7, 30):
            # the regime looks at ALL earlier pool rows, not just this period's
            side = regime(P, W)[msk]
            res_[f"R{W}"] = judge(Q, np.where(side > 0, Q.long, Q.short), f"R W={W}d{' (primary)' if W == 14 else ''}  short {np.mean(side < 0)*100:.0f}%")
        print("  -- §4.21 two-sided breakout (per spike, untriggered = 0)")
        for k in (0.03, 0.02, 0.05):
            b, f = breakout(h, l, c, k)
            res_[f"B{k}"] = judge(Q, b, f"B k={k:.0%}{' (primary)' if k == 0.03 else ''}  filled {f.mean()*100:.0f}%")
            print(f"      per filled trade {b[f].mean()*100:+.2f}%  win {(b[f] > 0.1).mean()*100:.0f}%  stop {(b[f] < -0.1).mean()*100:.0f}%")
        b, f = breakout(h, l, c, 0.03, use_trail=True)
        res_["B0.03_trail"] = judge(Q, b, "B k=3% + 15% trail (secondary)")
        out[lab] = res_
    (OUT_DIR / "side_free.json").write_text(json.dumps(out, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
