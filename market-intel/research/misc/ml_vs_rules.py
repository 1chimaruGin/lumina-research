#!/usr/bin/env python3
"""
Rule-based or ML? Settle it on the metric that pays: net return per trade.

    python ml_vs_rules.py --days 7

The live picker is RULE-BASED: 15 hand-chosen conditions, each fired on a
within-day rank threshold, combined by a naive-Bayes weight fitted from past
data. The weights are learned, but the structure is hand-built — no model
chooses the features, the interactions or the thresholds.

The obvious question is whether a real model does better. This runs three
scorers over IDENTICAL walk-forward folds and scores them on the same thing:

    NB rules   the current system
    LOGIT      L2 logistic regression on all features — the linear ceiling
    GBM        gradient boosting — free to find interactions the rules cannot

Comparison is on net return per trade of the top-1 daily pick, not AUC. AUC
rewards ranking the whole distribution well; we only ever act on the single
best name per day, and those are different objectives. Accuracy is reported
alongside, since it is what gets asked about, but return is what decides.

Leakage guard: `mult`, `peak`, `entry` and friends are outcomes, and one of them
(`excess_peak`) once produced AUC 0.9997 here. Any feature correlating above
0.85 with the label aborts the run rather than quietly winning.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sklearn.ensemble import HistGradientBoostingClassifier   # noqa: E402
from sklearn.linear_model import LogisticRegression           # noqa: E402
from sklearn.preprocessing import StandardScaler              # noqa: E402

from ensemble_tune import fire_matrix, fit                    # noqa: E402
from profit_eval import kl, simulate_grid                     # noqa: E402
from vss.config import DATA_DIR, OUT_DIR                      # noqa: E402

DROP = {"symbol", "day", "ts", "up_first", "pumped", "peak", "trough",
        "mult", "entry", "win", "q", "chain", "base", "Y", "_r", "_s",
        "_fire", "excess_peak", "pumped_excess", "btc_fwd"}


def feature_cols(df: pd.DataFrame) -> list[str]:
    return [c for c in df.columns
            if c not in DROP and pd.api.types.is_numeric_dtype(df[c])]


def assert_no_leak(df: pd.DataFrame, feats: list[str], y: np.ndarray) -> None:
    ok = np.isfinite(y)
    for c in feats:
        v = df[c].to_numpy(dtype=float)
        m = ok & np.isfinite(v)
        if m.sum() < 100:
            continue
        r = abs(np.corrcoef(v[m], y[m])[0, 1])
        if np.isfinite(r) and r > 0.85:
            sys.exit(f"LEAK: {c} correlates {r:.3f} with the label")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--pump", type=float, default=0.50)
    ap.add_argument("--sample", type=int, default=64000)
    ap.add_argument("--fee-bps", type=float, default=4.5)
    ap.add_argument("--slip-bps", type=float, default=25.0)
    ap.add_argument("--fund-bps-day", type=float, default=3.0)
    a = ap.parse_args()

    df = pd.read_parquet(DATA_DIR / "ml_dataset_depth_all.parquet")
    if len(df) > a.sample:
        df = df.sample(a.sample, random_state=1)
    df = df.sort_values("ts").reset_index(drop=True)
    df["q"] = df["day"].dt.to_period("Q").astype(str)

    print("labelling…", flush=True)
    RULE = (a.pump, 0.20)
    lab = simulate_grid(df, [(a.pump, 0.0)], a.days, 0, 0, 0)[(a.pump, 0.0)]
    df["Y"] = (lab >= a.pump - 0.001).astype(float)
    df = df[np.isfinite(lab)].reset_index(drop=True)

    feats = feature_cols(df)
    assert_no_leak(df, feats, df["Y"].to_numpy())
    print(f"{len(df):,} events | {len(feats)} features | "
          f"base {df['Y'].mean()*100:.2f}%\n", flush=True)

    quarters = sorted(df["q"].unique())
    picks = {k: [] for k in ("NB rules", "LOGIT", "GBM")}
    for i, q in enumerate(quarters):
        if i < 2:
            continue
        tr, te = df[df["q"] < q], df[df["q"] == q].copy()
        if len(tr) < 3000 or len(te) < 300:
            continue
        ytr = tr["Y"].to_numpy()

        # --- current system ---------------------------------------------
        cuts, wts, size = fit(tr, ytr, [0.20], tune=False)
        F = fire_matrix(te, cuts)
        w = np.array([wts.get(c, 0.0) / size.get(c, 1.0) for c in F.columns])
        te["s_NB rules"] = F.to_numpy().astype(float) @ w

        Xtr = tr[feats].to_numpy(dtype=float)
        Xte = te[feats].to_numpy(dtype=float)

        # --- linear ceiling ---------------------------------------------
        med = np.nanmedian(Xtr, axis=0)
        Xtr_f = np.where(np.isfinite(Xtr), Xtr, med)
        Xte_f = np.where(np.isfinite(Xte), Xte, med)
        sc = StandardScaler().fit(Xtr_f)
        lr = LogisticRegression(max_iter=2000, C=0.5, class_weight="balanced")
        lr.fit(sc.transform(Xtr_f), ytr)
        te["s_LOGIT"] = lr.predict_proba(sc.transform(Xte_f))[:, 1]

        # --- boosted trees ----------------------------------------------
        gb = HistGradientBoostingClassifier(
            max_iter=300, learning_rate=0.06, max_leaf_nodes=31,
            min_samples_leaf=60, l2_regularization=1.0,
            early_stopping=True, validation_fraction=0.15, random_state=0)
        gb.fit(Xtr, ytr)
        te["s_GBM"] = gb.predict_proba(Xte)[:, 1]

        for k in picks:
            picks[k].append(te.sort_values(f"s_{k}", ascending=False)
                              .groupby("day").head(1))
        print(f"  {q} fitted (train {len(tr):,} / test {len(te):,})", flush=True)

    print(f"\nTOP-1 DAILY PICK, +{a.pump:.0%} within {a.days}d, "
          f"TP +{RULE[0]:.0%} / SL -{RULE[1]:.0%} net of costs\n")
    print(f"{'scorer':<12}{'n':>6}{'acc%':>8}{'net%/trade':>12}{'boot 95% CI':>20}"
          f"{'qtrs +':>8}")
    out = []
    for k, lst in picks.items():
        P = pd.concat(lst).reset_index(drop=True)
        P["_r"] = simulate_grid(P, [RULE], a.days, a.fee_bps, a.slip_bps,
                                a.fund_bps_day)[RULE]
        r = P["_r"].dropna().to_numpy()
        rng = np.random.default_rng(7)
        bs = r[rng.integers(0, len(r), size=(4000, len(r)))].mean(axis=1)
        lo, hi = np.percentile(bs, 2.5) * 100, np.percentile(bs, 97.5) * 100
        qg = P.groupby("q")["_r"].mean()
        pos = int((qg > 0).sum())
        print(f"{k:<12}{len(P):>6}{P['Y'].mean()*100:>7.1f}%"
              f"{r.mean()*100:>+11.2f}%{f'[{lo:+.2f}, {hi:+.2f}]':>20}"
              f"{f'{pos}/{len(qg)}':>8}")
        out.append({"scorer": k, "n": len(P), "acc%": P["Y"].mean() * 100,
                    "net%": r.mean() * 100, "ci_lo": lo, "ci_hi": hi,
                    "qtrs_pos": pos, "qtrs": len(qg)})
        P.to_csv(OUT_DIR / f"mlvr_{k.replace(' ', '_')}.csv", index=False)

    R = pd.DataFrame(out)
    R.to_csv(OUT_DIR / "ml_vs_rules.csv", index=False)
    b = R.sort_values("net%", ascending=False).iloc[0]
    nb = R[R.scorer == "NB rules"].iloc[0]
    print(f"\nbest: {b['scorer']}  {b['net%']:+.2f}%/trade")
    if b["scorer"] != "NB rules":
        gain = b["net%"] - nb["net%"]
        overlap = b["ci_lo"] < nb["ci_hi"]
        print(f"  vs NB rules {nb['net%']:+.2f}%  -> {gain:+.2f}pp"
              f"{'  (CIs OVERLAP — not established)' if overlap else '  (CIs separate)'}")
    else:
        print("  the hand-built rules are not beaten by either model here")
    print(f"-> {OUT_DIR / 'ml_vs_rules.csv'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
