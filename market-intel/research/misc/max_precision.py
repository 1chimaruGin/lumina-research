#!/usr/bin/env python3
"""
What is the HIGHEST precision any rule achieves on this data?

    python max_precision.py

The question is whether 99.99% precision on "this coin gains 30% today" is
reachable. Rather than argue from theory, this searches the data for the most
accurate rule that exists at all — across the model score, every raw feature,
and every pairwise combination — and reports the empirical maximum at several
minimum sample sizes.

Two guards, because a maximum found by searching is biased upward by
construction:

    HOLDOUT      every rule is found on the first 70% of days and its precision
                 is then re-measured on the last 30%, which it never saw. The
                 in-sample number is the illusion; the out-of-sample number is
                 the answer.
    MIN SUPPORT  a rule that fires 3 times and is right 3 times reads as 100%
                 precision and means nothing. Results are reported separately at
                 n >= 10, 30, 100 and 300.

Also reported: the likelihood ratio 99.99% would require at this base rate, and
the largest lift actually observed, so the size of the gap is explicit rather
than rhetorical.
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


def wilson_lo(k, n, z=1.96):
    if n == 0:
        return np.nan
    p = k/n; d = 1+z*z/n; c = (p+z*z/(2*n))/d
    h = z*np.sqrt(p*(1-p)/n + z*z/(4*n*n))/d
    return 100*max(c-h, 0)


D = pd.read_parquet(DATA_DIR / "daily_panel.parquet")
D = D[(D["open"] > 0) & D["high"].notna()].copy()
D["gain"] = D["high"]/D["open"] - 1.0
D = D[D["gain"].between(-0.5, 30)]
D["Y"] = (D["gain"] >= 0.30).astype(float)
try:
    sc = pd.read_parquet(OUT_DIR / "pump30_scored.parquet")[["symbol", "day", "_p"]]
    D = D.merge(sc, on=["symbol", "day"], how="left")
except Exception:                                              # noqa: BLE001
    D["_p"] = np.nan

base = D["Y"].mean()
print(f"{len(D):,} coin-days | base rate {base*100:.3f}%\n")
need = 0.9999/0.0001 * (1-base)/base
print(f"To reach 99.99% precision from a {base*100:.2f}% base rate you need a")
print(f"likelihood ratio of {need:,.0f}x.\n")

# STRICTLY PRIOR-DAY ONLY. The first pass included gain_hi — which IS the
# label, since Y = (gain_hi >= 0.30) — plus qv_ratio, mcap_proxy,
# dd_from_30d_high and range_pos_30d, all of which use SAME-DAY price or
# volume. It duly "found" 100% precision rules that were restatements of the
# answer. Same-day quantities cannot appear in a search for a predictor.
D = D.sort_values(["symbol", "day"])
for c in ("oi_usd", "global_acct_ratio", "top_pos_ratio", "taker_ratio"):
    if c in D.columns:
        D[f"{c}_p1"] = D.groupby("symbol")[c].shift(1)
D["gain_p1"] = D.groupby("symbol")["gain"].shift(1)
D["gain_p2"] = D.groupby("symbol")["gain"].shift(2)
FE = [c for c in ["_p", "rvol_30d", "ret_prior_1d", "ret_prior_7d",
                  "ret_prior_30d", "age_days", "qv_ma20", "qv_prev",
                  "gain_p1", "gain_p2", "oi_usd_p1", "global_acct_ratio_p1",
                  "top_pos_ratio_p1", "taker_ratio_p1"]
      if c in D.columns and D[c].notna().sum() > 20_000]
lab = D["Y"].to_numpy(float)
for c in list(FE):
    v = D[c].to_numpy(float); m = np.isfinite(v) & np.isfinite(lab)
    if m.sum() > 5000:
        r = abs(np.corrcoef(v[m], lab[m])[0, 1])
        if np.isfinite(r) and r > 0.5:
            print(f"  dropping {c}: corr {r:.3f} with the label")
            FE.remove(c)
cut = D["day"].quantile(0.70)
tr, te = D[D["day"] <= cut], D[D["day"] > cut]
print(f"searching {len(FE)} features, single and paired thresholds")
print(f"train {len(tr):,} rows / holdout {len(te):,} rows\n", flush=True)

# candidate masks: extreme quantiles of each feature, both tails
def masks(df, ref):
    out = {}
    for c in FE:
        v = df[c].to_numpy(float)
        for q in (0.90, 0.97, 0.99, 0.995, 0.999):
            hi = np.nanquantile(ref[c].to_numpy(float), q)
            lo = np.nanquantile(ref[c].to_numpy(float), 1-q)
            out[f"{c}>{q}"] = v >= hi
            out[f"{c}<{1-q:.3f}"] = v <= lo
    return out


mtr, mte = masks(tr, tr), masks(te, tr)
ytr, yte = tr["Y"].to_numpy(), te["Y"].to_numpy()
keys = list(mtr)
rows = []
for i, a in enumerate(keys):
    for b in keys[i:]:
        m = mtr[a] & mtr[b] if a != b else mtr[a]
        n = int(np.nansum(m))
        if n < 10:
            continue
        p = float(np.nanmean(ytr[m]))
        if p < 0.15:
            continue
        m2 = mte[a] & mte[b] if a != b else mte[a]
        n2 = int(np.nansum(m2))
        p2 = float(np.nanmean(yte[m2])) if n2 >= 5 else np.nan
        rows.append({"rule": a if a == b else f"{a} AND {b}",
                     "n_tr": n, "prec_tr": p*100,
                     "n_te": n2, "prec_te": p2*100 if n2 >= 5 else np.nan})
R = pd.DataFrame(rows)
R.to_csv(OUT_DIR / "max_precision.csv", index=False)
print(f"{len(R):,} rules with in-sample precision >= 15%\n")

print("HIGHEST IN-SAMPLE PRECISION, and what it does out of sample")
print(f"  {'min n':<8}{'best in-sample':>16}{'n':>7}{'-> holdout':>12}{'n':>7}"
      f"{'CI floor':>10}")
for mn in (10, 30, 100, 300):
    s = R[R["n_tr"] >= mn].sort_values("prec_tr", ascending=False)
    if not len(s):
        continue
    b = s.iloc[0]
    lo = (wilson_lo(int(round(b["prec_te"]/100*b["n_te"])), int(b["n_te"]))
          if np.isfinite(b["prec_te"]) else np.nan)
    print(f"  n>={mn:<5}{b['prec_tr']:>15.1f}%{int(b['n_tr']):>7}"
          f"{b['prec_te']:>11.1f}%{int(b['n_te']) if np.isfinite(b['n_te']) else 0:>7}"
          f"{lo:>9.1f}%")

print("\nBEST OUT-OF-SAMPLE PRECISION (the honest ceiling)")
v = R.dropna(subset=["prec_te"])
print(f"  {'min n (holdout)':<18}{'precision':>11}{'n':>7}{'CI floor':>10}  rule")
for mn in (10, 30, 100, 300):
    s = v[v["n_te"] >= mn].sort_values("prec_te", ascending=False)
    if not len(s):
        continue
    b = s.iloc[0]
    lo = wilson_lo(int(round(b["prec_te"]/100*b["n_te"])), int(b["n_te"]))
    print(f"  n>={mn:<14}{b['prec_te']:>10.1f}%{int(b['n_te']):>7}{lo:>9.1f}%"
          f"  {b['rule'][:46]}")

best = v[v["n_te"] >= 30].sort_values("prec_te", ascending=False)
if len(best):
    bp = best.iloc[0]["prec_te"]/100
    lift = bp/base
    print(f"\n  best honest precision: {bp*100:.1f}%  (lift {lift:.0f}x)")
    print(f"  99.99% needs lift {need:,.0f}x -> short by a factor of "
          f"{need/lift:,.0f}")
