#!/usr/bin/env python3
"""
Can a model find what single features could not?

    python ml_experiment.py --target up_first
    python ml_experiment.py --target pumped --folds 6

Every test so far ranked on ONE feature, or averaged ranks across several. Both
are structurally blind to interactions — "low open interest AND retail crowded
long AND BTC above its 30d mean" cannot be expressed by averaging three ranks,
and rank-averaging actively destroyed signal five times out of five. Gradient
boosting can represent that, so it is a genuinely different hypothesis rather
than another spin of the same wheel.

Three rules that decide whether the answer means anything:

1. TIME-ORDERED folds. Train strictly on the past, test strictly on the future,
   walking forward. Random k-fold would let the model learn from a coin's future
   and score itself on its own past — the single easiest way to manufacture a
   fake edge in market data.

2. PRECISION AT THRESHOLD is the metric, not accuracy or AUC. The question is
   "when the model says GO, how often is it right?" — so what matters is
   precision among the top-confidence predictions, and how many calls that
   leaves. A model that is 90% precise on three trades a year is useless; one
   that is 60% precise on hundreds may not be.

3. A BASELINE that is beaten honestly. Predicting the majority class scores the
   base rate for free, so any precision at or below the base rate is nothing.

The default target is `up_first` (direction), because that is the gap. `pumped`
is available to confirm the model can learn the easy thing (movement) — if it
cannot beat base rate even there, the pipeline is broken rather than the market
being efficient.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import roc_auc_score

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from vss.config import DATA_DIR, OUT_DIR                  # noqa: E402

# Anything derived from the future. `excess_peak = peak - btc_fwd` once leaked
# the label straight into the features and produced AUC 0.9997 / 100% precision
# — a number that should be read as "find the bug", never as a discovery.
# `btc_fwd` is BTC's FORWARD return, so it is future data too.
DROP = {"symbol", "day", "ts", "up_first", "pumped", "peak", "trough",
        "mult", "entry", "win", "q", "chain", "base",
        "excess_peak", "pumped_excess", "btc_fwd"}


def _assert_no_leak(df, feats, target):
    """Refuse to train if a feature is suspiciously correlated with the label."""
    import numpy as np
    bad = []
    y = df[target].astype(float)
    for c in feats:
        x = df[c].astype(float)
        m = x.notna() & y.notna()
        if m.sum() < 50:
            continue
        r = abs(np.corrcoef(x[m], y[m])[0, 1])
        if np.isfinite(r) and r > 0.85:
            bad.append((c, r))
    if bad:
        raise SystemExit("LEAK: feature(s) almost perfectly predict the label: "
                         + ", ".join(f"{c} r={r:.3f}" for c, r in bad))


def feature_cols(df: pd.DataFrame) -> list[str]:
    out = []
    for c in df.columns:
        if c in DROP:
            continue
        if pd.api.types.is_numeric_dtype(df[c]):
            out.append(c)
    return out


def walk_forward(df: pd.DataFrame, feats: list[str], target: str,
                 folds: int) -> pd.DataFrame:
    """Train on everything before the fold, test on the fold. Never the reverse."""
    df = df.sort_values("day").reset_index(drop=True)
    edges = np.linspace(0, len(df), folds + 1).astype(int)
    rows = []
    for k in range(1, folds):
        tr = df.iloc[: edges[k]]
        te = df.iloc[edges[k]: edges[k + 1]]
        if len(te) < 200 or tr[target].nunique() < 2:
            continue
        m = HistGradientBoostingClassifier(
            max_iter=300, learning_rate=0.06, max_depth=5,
            min_samples_leaf=40, l2_regularization=1.0, random_state=0)
        m.fit(tr[feats], tr[target])
        p = m.predict_proba(te[feats])[:, 1]
        rows.append(pd.DataFrame({
            "fold": k, "day": te["day"].values, "symbol": te["symbol"].values,
            "p": p, "y": te[target].values}))
    return pd.concat(rows, ignore_index=True) if rows else pd.DataFrame()


def precision_at(pred: pd.DataFrame, base: float) -> pd.DataFrame:
    """Precision if you only act on the most confident X% of predictions."""
    out = []
    for frac in (1.0, 0.50, 0.20, 0.10, 0.05, 0.02, 0.01):
        n = max(int(len(pred) * frac), 20)
        top = pred.nlargest(n, "p")
        out.append({
            "act_on_top": f"{frac:.0%}",
            "n_calls": len(top),
            "precision%": top["y"].mean() * 100,
            "vs_base_pp": (top["y"].mean() - base) * 100,
            "min_conf": top["p"].min(),
        })
    return pd.DataFrame(out)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", default=None)
    ap.add_argument("--target", default="up_first", choices=["up_first", "pumped"])
    ap.add_argument("--folds", type=int, default=6)
    args = ap.parse_args()

    path = Path(args.data or DATA_DIR / "ml_dataset_20pct_7d.parquet")
    if not path.exists():
        sys.exit(f"no dataset at {path} — run build_dataset.py first")
    df = pd.read_parquet(path)
    feats = feature_cols(df)
    df = df.dropna(subset=[args.target])
    base = df[args.target].mean()

    print(f"{len(df):,} rows | {len(feats)} features | target={args.target}")
    print(f"base rate {base*100:.1f}%  ({df['day'].min():%Y-%m-%d} .. "
          f"{df['day'].max():%Y-%m-%d})")
    print(f"walk-forward, {args.folds} folds, train=past only\n")
    _assert_no_leak(df, feats, args.target)

    pred = walk_forward(df, feats, args.target, args.folds)
    if pred.empty:
        sys.exit("no folds produced predictions")

    auc = roc_auc_score(pred["y"], pred["p"])
    print(f"OOS AUC {auc:.4f}   (0.50 = no information)\n")
    tbl = precision_at(pred, base)
    print(tbl.to_string(index=False, float_format=lambda v: f"{v:,.2f}"))

    best = tbl.loc[tbl["precision%"].idxmax()]
    print(f"\nbest: acting on the top {best['act_on_top']} of predictions gives "
          f"{best['precision%']:.1f}% precision on {int(best['n_calls'])} calls")
    print(f"      base rate is {base*100:.1f}%, so that is "
          f"{best['vs_base_pp']:+.1f}pp")
    if best["precision%"] < 90:
        need = 9 * (1 - base) / base
        print(f"\n90% precision needs a {need:.0f}x likelihood ratio at this base "
              f"rate.\nThe model reaches {best['precision%']:.1f}%.")

    pred.to_csv(OUT_DIR / f"ml_pred_{args.target}.csv", index=False)
    print(f"\n-> {OUT_DIR / f'ml_pred_{args.target}.csv'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
