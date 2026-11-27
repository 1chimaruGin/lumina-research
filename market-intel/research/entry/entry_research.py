#!/usr/bin/env python3
"""
Best entry for the spikes the size model likes (score >= 0.80).

    python entry_research.py --min-pct 0.80

Selection is settled; this asks what to do in the minutes AFTER a spike we have
decided to take.  Every rule is simulated on the stored minute paths -- high,
low and close for 1,440 minutes, as ratios to the current entry -- so the
baseline reproduces the recorded outcome exactly and each variant differs only
in where it gets in.

  now          the mid of the candle after the spike (what we do today)
  wait N       market at the close N minutes later
  dip -x%      a limit x% below, filled if price trades there within W minutes
  break +x%    only enter once price has already run x%, within W minutes

A limit that never fills is not a trade, so each rule is judged twice: on the
fills it got, and per signal with unfilled signals counted as zero.  The period
is split in half as a stability check, because a rule that only works in one
half is a rule fitted to one half.
"""

from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import argparse
import json

import numpy as np
import pandas as pd

from vss.config import OUT_DIR

HI, LO, CL = 0, 1, 2
STOP, TARGET = -0.05, 0.05          # the user's rule: peak > +5%, never -5% first


def outcomes(P: np.ndarray, j: int, fill: float) -> dict | None:
    """Peak and worst-before-peak from the bar AFTER the fill, at `fill` price."""
    seg = P[j + 1:]
    seg = seg[~np.isnan(seg[:, HI])]
    if not len(seg):
        return None
    h, l = seg[:, HI]/fill, seg[:, LO]/fill
    pk = int(np.argmax(h))
    return {"peak": float(h.max() - 1.0),
            "worst_pre": float(l[:pk + 1].min() - 1.0),
            "minutes": len(seg)}


def rule_now(P):
    return 0 - 1, 1.0                      # j = -1: measured from the first bar


def rule_wait(P, n):
    if n - 1 >= len(P) or np.isnan(P[n - 1, CL]):
        return None
    return n - 1, float(P[n - 1, CL])


def rule_dip(P, x, w):
    lvl = 1.0 - x
    seg = P[:w]
    hit = np.where(seg[:, LO] <= lvl)[0]
    return (int(hit[0]), lvl) if len(hit) else None


def rule_break(P, x, w):
    lvl = 1.0 + x
    seg = P[:w]
    hit = np.where(seg[:, HI] >= lvl)[0]
    return (int(hit[0]), lvl) if len(hit) else None


def rule_or_wait(P, base, w):
    """Trigger if it comes within w minutes, otherwise take the market there.
    A limit that never fills costs the whole signal; this keeps the fill."""
    got = base(P)
    return got if got is not None else rule_wait(P, w)


def build_rules(waits, dips, breaks, windows):
    R = {"now (baseline)": rule_now}
    for n in waits:
        R[f"wait {n}m"] = (lambda P, n=n: rule_wait(P, n))
    for w in windows:
        for x in dips:
            R[f"dip -{x*100:.0f}% /{w}m"] = (lambda P, x=x, w=w: rule_dip(P, x, w))
        for x in breaks:
            R[f"break +{x*100:.0f}% /{w}m"] = (lambda P, x=x, w=w: rule_break(P, x, w))
    for w in windows:
        for x in breaks[:3]:
            R[f"break +{x*100:.0f}% else {w}m"] = (
                lambda P, x=x, w=w: rule_or_wait(P, lambda Q: rule_break(Q, x, w), w))
        for x in dips[:3]:
            R[f"dip -{x*100:.0f}% else {w}m"] = (
                lambda P, x=x, w=w: rule_or_wait(P, lambda Q: rule_dip(Q, x, w), w))
    return R


def evaluate(R, A, idx):
    rows = []
    for name, fn in R.items():
        for k in idx:
            P = A[k]
            got = fn(P)
            if got is None:
                rows.append({"rule": name, "i": k, "filled": 0})
                continue
            j, f = got
            o = outcomes(P, j, f)
            if o is None:
                rows.append({"rule": name, "i": k, "filled": 0})
                continue
            rows.append({"rule": name, "i": k, "filled": 1, **o})
    return pd.DataFrame(rows)


def summarise(E, n_signals):
    out = []
    for name, g in E.groupby("rule", sort=False):
        f = g[g.filled == 1]
        hit = ((f.peak > TARGET) & (f.worst_pre >= STOP)).mean() if len(f) else np.nan
        out.append({
            "rule": name, "fills": len(f), "fill_rate": len(f)/n_signals,
            "mean_peak": f.peak.mean() if len(f) else np.nan,
            "median_peak": f.peak.median() if len(f) else np.nan,
            "p10": (f.peak >= 0.10).mean() if len(f) else np.nan,
            "p25": (f.peak >= 0.25).mean() if len(f) else np.nan,
            "hit": hit,
            "stopped": (f.worst_pre < STOP).mean() if len(f) else np.nan,
            # per signal: an unfilled limit earns nothing, and must be charged for it
            "peak_per_signal": f.peak.sum()/n_signals if len(f) else 0.0,
            "hit_per_signal": (((f.peak > TARGET) & (f.worst_pre >= STOP)).sum()/n_signals
                               if len(f) else 0.0),
        })
    return pd.DataFrame(out)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--min-pct", type=float, default=0.80)
    ap.add_argument("--windows", default="15,60")
    a = ap.parse_args()

    F = pd.read_csv(OUT_DIR / "feat50.csv")
    F["i"] = np.arange(len(F))
    S = pd.read_parquet(OUT_DIR / "logpk_pct.parquet").dropna(subset=["pct"])
    M = F.merge(S[["symbol", "ts", "pct"]], on=["symbol", "ts"], how="inner")
    M = M[M.pct >= a.min_pct].sort_values("ts").reset_index(drop=True)
    A = np.load(OUT_DIR / "feat50_paths.npy", mmap_mode="r")
    idx = M.i.to_numpy()
    print(f"\n  {len(M)} spikes with score >= {a.min_pct:.2f}   "
          f"{M.date.min()} -> {M.date.max()}   {M.symbol.nunique()} tokens")

    R = build_rules([1, 2, 3, 5, 10, 15, 30, 60], [0.01, 0.02, 0.03, 0.05],
                    [0.01, 0.02, 0.03, 0.05],
                    [int(w) for w in a.windows.split(",")])
    E = evaluate(R, A, idx)

    # self-check: the baseline must reproduce what the scan recorded
    base = E[(E.rule == "now (baseline)") & (E.filled == 1)].set_index("i")
    ref = M.set_index("i").loc[base.index]
    d = float(np.nanmax(np.abs(base.peak.to_numpy() - ref.max_gain.to_numpy())))
    print(f"  baseline vs recorded peak, largest difference: {d:.2e}"
          f"{'  OK' if d < 1e-6 else '  MISMATCH'}")

    S_all = summarise(E, len(M)).sort_values("peak_per_signal", ascending=False)
    print(f"\n  {'rule':<18}{'fills':>7}{'fill%':>7}{'mean pk':>9}{'med pk':>8}"
          f"{'>=10%':>7}{'>=25%':>7}{'hit':>7}{'stopped':>9}{'pk/signal':>11}")
    for _, r in S_all.iterrows():
        print(f"  {r['rule']:<18}{r.fills:>7.0f}{r.fill_rate:>7.0%}{r.mean_peak:>9.2%}"
              f"{r.median_peak:>8.2%}{r.p10:>7.1%}{r.p25:>7.1%}{r.hit:>7.1%}"
              f"{r.stopped:>9.1%}{r.peak_per_signal:>11.2%}")

    half = M.ts.median()
    print("\n  stability: same rules, first half vs second half (peak per signal)")
    parts = {}
    for lab, sel in (("first", M.ts <= half), ("second", M.ts > half)):
        sub = M[sel]
        parts[lab] = summarise(E[E.i.isin(sub.i)], len(sub)).set_index("rule")
    top = S_all.head(8)["rule"]
    for name in top:
        a1, a2 = parts["first"].loc[name], parts["second"].loc[name]
        print(f"    {name:<18} {a1.peak_per_signal:>8.2%}   {a2.peak_per_signal:>8.2%}"
              f"   fills {a1.fills:>4.0f} / {a2.fills:>4.0f}")

    (OUT_DIR / f"entry_research_{a.min_pct:.2f}.json").write_text(
        json.dumps({"n": int(len(M)), "min_pct": a.min_pct,
                    "rules": S_all.to_dict("records")}, indent=1, default=float))
    print(f"\n  wrote {OUT_DIR / f'entry_research_{a.min_pct:.2f}.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
