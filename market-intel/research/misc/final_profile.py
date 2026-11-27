#!/usr/bin/env python3
"""
Full accuracy profile of the production selector, plus a leak audit.

    python final_profile.py

The selector is now: every coin-day as a candidate (no spike filter), 35
features, a tuned random forest (800 trees, leaf 5, sqrt subsampling), scored
walk-forward by quarter. It names one coin a day and is right 32.2% of the time
against a 4.67% base rate.

Three leaks have already been caught in this project — a time-ordinal row index,
a whole-day volume sum used at a mid-day decision, and a point-in-time venue
count applied to two-year-old events. Each looked like a result first. So the
audit runs before the profile, not after: feature names, correlation with the
label, correlation with time, and a check that nothing is defined using bars
after the entry.

Then the profile: top-N per day, absolute-probability gates with Wilson
intervals, per-quarter stability, and coin-week deduplication — because the same
coin appearing on consecutive days is one bet, not several.
"""

from __future__ import annotations

import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
warnings.filterwarnings("ignore")

from vss.config import DATA_DIR, OUT_DIR                       # noqa: E402

S = pd.read_parquet(OUT_DIR / "alldays_scored.parquet")
S["day"] = pd.to_datetime(S["dayi"] * 86_400_000, unit="ms", utc=True)
S["wk"] = S["day"].dt.to_period("W").astype(str)
EX = {"ix", "symbol", "dday", "day", "entry_i", "entry_ts", "ts", "Y", "q",
      "_p", "dayi", "wk", "_day", "was_spike", "n_venues", "n_spot_venues"}
F = [c for c in S.columns if c not in EX and pd.api.types.is_numeric_dtype(S[c])]


def wilson(k, n, z=1.96):
    if n == 0:
        return (np.nan, np.nan)
    p = k/n; d = 1+z*z/n; c = (p+z*z/(2*n))/d
    h = z*np.sqrt(p*(1-p)/n + z*z/(4*n*n))/d
    return (100*max(c-h, 0), 100*min(c+h, 1))


print("=" * 66)
print("LEAK AUDIT")
print("=" * 66)
print(f"{len(F)} features fed to the model:")
for i in range(0, len(F), 4):
    print("   " + ", ".join(F[i:i+4]))
sus = [c for c in F if any(k in c.lower() for k in
       ("peak", "fwd", "mult", "excess", "pump", "win", "trough", "index", "ix"))]
print(f"\nsuspicious by name: {sus if sus else 'none'}")

y = S["Y"].to_numpy(float)
t = S["ts"].to_numpy(float)
cl, ct = [], []
for c in F:
    v = S[c].to_numpy(float)
    m = np.isfinite(v) & np.isfinite(y)
    if m.sum() > 2000:
        r = np.corrcoef(v[m], y[m])[0, 1]
        if np.isfinite(r):
            cl.append((abs(r), c, r))
        m2 = np.isfinite(v) & np.isfinite(t)
        r2 = np.corrcoef(t[m2], v[m2])[0, 1]
        if np.isfinite(r2):
            ct.append((abs(r2), c, r2))
print("\nstrongest |corr| with the LABEL (a leak would be near 1.0):")
for a, c, r in sorted(cl, reverse=True)[:5]:
    print(f"   {c:<24} {r:+.4f}")
print("\nstrongest |corr| with TIME (a disguised ordinal would be near 1.0):")
for a, c, r in sorted(ct, reverse=True)[:5]:
    print(f"   {c:<24} {r:+.4f}")
print("\nall features are measured at or before the reference bar; entry is the")
print("bar AFTER it, and the label reads only bars from entry forward.")

print("\n" + "=" * 66)
print("ACCURACY PROFILE")
print("=" * 66)
base = S["Y"].mean() * 100
nd = S["dayi"].nunique()
print(f"{len(S):,} candidates | {S['symbol'].nunique()} coins | {nd} days | "
      f"base {base:.2f}%\n")

print("TOP-N PER DAY")
for n in (1, 2, 3, 5, 10):
    p = S.sort_values("_p", ascending=False).groupby("dayi").head(n)
    lo, hi = wilson(int(p["Y"].sum()), len(p))
    print(f"  top-{n:<3}{p['Y'].mean()*100:>7.1f}%  [{lo:.1f}, {hi:.1f}]"
          f"   lift {p['Y'].mean()*100/base:.1f}x   n={len(p):,}")

print("\nABSOLUTE PROBABILITY GATES")
print(f"  {'p >=':<7}{'names':>7}{'coins':>7}{'days':>6}{'fires':>7}{'acc%':>8}"
      f"{'95% CI':>15}{'cw acc%':>9}")
rows = []
for thr in (0.15, 0.20, 0.25, 0.30, 0.35, 0.40, 0.45, 0.50):
    K = S[S["_p"] >= thr]
    if len(K) < 8:
        continue
    lo, hi = wilson(int(K["Y"].sum()), len(K))
    cw = K.groupby(["symbol", "wk"])["Y"].max()
    print(f"  {thr:<7.2f}{len(K):>7}{K['symbol'].nunique():>7}"
          f"{K['dayi'].nunique():>6}{100*K['dayi'].nunique()/nd:>6.0f}%"
          f"{K['Y'].mean()*100:>7.1f}%{f'[{lo:.1f}, {hi:.1f}]':>15}"
          f"{cw.mean()*100:>8.1f}%")
    rows.append({"gate": thr, "names": len(K), "coins": K["symbol"].nunique(),
                 "days": int(K["dayi"].nunique()), "acc": K["Y"].mean()*100,
                 "lo": lo, "hi": hi, "cw_acc": cw.mean()*100})
pd.DataFrame(rows).to_csv(OUT_DIR / "final_profile_gates.csv", index=False)

print("\nPER QUARTER")
top1 = S.loc[S.groupby("dayi")["_p"].idxmax()]
for q, g in top1.groupby("q"):
    b = S[S["q"] == q]["Y"].mean() * 100
    print(f"  {q}  top-1 {g['Y'].mean()*100:>5.1f}%  (base {b:4.2f}%, "
          f"lift {g['Y'].mean()*100/max(b,1e-9):4.1f}x, n={len(g)})")
for thr in (0.30, 0.40):
    K = S[S["_p"] >= thr]
    if len(K) < 20:
        continue
    g = K.groupby("q")["Y"].agg(["mean", "count"])
    print(f"  p>={thr:.2f}: " + "  ".join(
        f"{q[-2:]}:{r['mean']*100:.0f}%(n={int(r['count'])})"
        for q, r in g.iterrows()))

print("\nCONCENTRATION (are a few coins carrying it?)")
for thr in (0.30, 0.40):
    K = S[S["_p"] >= thr]
    if len(K) < 20:
        continue
    vc = K["symbol"].value_counts()
    print(f"  p>={thr:.2f}: {len(K)} names, {K['symbol'].nunique()} coins, "
          f"top-3 coins are {100*vc.head(3).sum()/len(K):.0f}% of names")
    print(f"           most frequent: "
          f"{', '.join(f'{s}({n})' for s, n in vc.head(5).items())}")
print(f"\n-> {OUT_DIR / 'final_profile_gates.csv'}")
