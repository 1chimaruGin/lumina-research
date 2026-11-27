#!/usr/bin/env python3
"""
Can the count ensemble be improved by tuning thresholds and weighting evidence?

    python ensemble_tune.py --barrier 0.20 --days 14

The count ensemble fires each of 15 conditions at a fixed quintile and adds up
how many fired. That is deliberately crude, and crudeness is what made it work:
six attempts at rank-AVERAGING all lost to the best single feature, because
averaging lets one strong condition be diluted by weak ones. Counting only ever
adds evidence.

But counting also throws information away. It treats every condition as equally
informative, and it fixes every threshold at the same quintile. The two obvious
refinements:

    TUNED   per-condition threshold, chosen on past data only
    NB      naive-Bayes log-likelihood weighting instead of a raw count

NB is the interesting one and also the one most likely to fail, for a reason
worth stating up front: these conditions are NOT independent. mcap_proxy,
base_qv and oi_usd are three views of "small coin"; ret_day, ret_prior_7d and
ret_since_first_spike are three views of "already moving". Naive Bayes will
count that shared evidence three times and become overconfident exactly where
the correlations are strongest. So a shrunk variant is tested alongside it,
where each weight is divided by the size of its correlation cluster.

Everything is walk-forward by quarter: thresholds, weights and cluster sizes all
come from strictly earlier data than the quarter being scored. The comparison
that matters is not "does NB beat the base rate" — it will — but "does NB beat
plain counting on the same folds".
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

from vss import klines                                    # noqa: E402
from vss.config import DATA_DIR, OUT_DIR                  # noqa: E402

CONDITIONS = {
    "rvol_1d": "hi", "px_range_in_cluster": "hi", "ret_prior_7d": "hi",
    "ret_since_first_spike": "hi", "ret_day": "hi", "spike_qv": "hi",
    "global_acct_ratio": "hi", "px_vs_spike_vwap": "hi", "n_spikes_7d": "hi",
    "drawdown_30d": "lo", "age_days": "lo", "base_qv": "lo",
    "mcap_proxy": "lo", "oi_usd": "lo", "range_pos_30d": "lo",
}

_C: dict[str, pd.DataFrame] = {}


def kl(sym: str) -> pd.DataFrame:
    if sym not in _C:
        if len(_C) >= 25:
            _C.pop(next(iter(_C)))
        _C[sym] = klines.load("um", sym)[["ts", "open", "high", "low"]]
    return _C[sym]


def outcomes(ev: pd.DataFrame, barrier: float, days: int) -> np.ndarray:
    """1 if +barrier is touched before -barrier within `days`, else 0."""
    H = days * 1440
    y = np.full(len(ev), np.nan)
    pos = {ix: k for k, ix in enumerate(ev.index)}
    for sym, grp in ev.groupby("symbol"):
        d = kl(sym)
        TS = d["ts"].to_numpy(); O = d["open"].to_numpy()
        HI = d["high"].to_numpy(); LO = d["low"].to_numpy()
        for ix, ts0 in zip(grp.index, grp["ts"].to_numpy()):
            i = int(np.searchsorted(TS, ts0)); e = i + 1
            if e + H >= len(d):
                continue
            en = O[e]
            if not np.isfinite(en) or en <= 0:
                continue
            hi = HI[e:e + H]; lo = LO[e:e + H]
            up, dn = en * (1 + barrier), en * (1 - barrier)
            iu = np.argmax(hi >= up) if (hi >= up).any() else 10 ** 9
            il = np.argmax(lo <= dn) if (lo <= dn).any() else 10 ** 9
            y[pos[ix]] = 1.0 if iu < il else 0.0
    return y


def day_rank(df: pd.DataFrame, col: str) -> pd.Series:
    """Rank WITHIN the day's cohort — what a live picker can actually see."""
    return df.groupby("day")[col].rank(pct=True)


def fire_matrix(df: pd.DataFrame, cuts: dict[str, float]) -> pd.DataFrame:
    out = {}
    for f, side in CONDITIONS.items():
        if f not in df:
            continue
        q = day_rank(df, f)
        c = cuts.get(f, 0.20)
        out[f] = (q >= 1 - c) if side == "hi" else (q <= c)
    return pd.DataFrame(out, index=df.index).fillna(False)


def fit(train: pd.DataFrame, ytr: np.ndarray, grid: list[float],
        tune: bool) -> tuple[dict, dict, dict]:
    """Per-condition cut, naive-Bayes weights, and correlation-cluster sizes."""
    ok = np.isfinite(ytr)
    base = float(np.nanmean(ytr))
    cuts, wts = {}, {}
    for f, side in CONDITIONS.items():
        if f not in train:
            continue
        q = day_rank(train, f)
        best, best_lr = 0.20, -1.0
        for c in (grid if tune else [0.20]):
            m = ((q >= 1 - c) if side == "hi" else (q <= c)).fillna(False).to_numpy()
            mm = m & ok
            if mm.sum() < 150 or (~m & ok).sum() < 150:
                continue
            p1 = float(np.nanmean(ytr[mm]))
            lr = (p1 / max(base, 1e-9))
            if lr > best_lr:
                best, best_lr = c, lr
        cuts[f] = best
        m = ((q >= 1 - best) if side == "hi" else (q <= best)).fillna(False).to_numpy()
        mm = m & ok
        if mm.sum() < 100:
            wts[f] = 0.0
            continue
        # P(fire|Y) with Laplace smoothing, so a rare cell cannot dominate
        n1, n0 = ok & (ytr == 1), ok & (ytr == 0)
        pf1 = (float((m & n1).sum()) + 1.0) / (float(n1.sum()) + 2.0)
        pf0 = (float((m & n0).sum()) + 1.0) / (float(n0.sum()) + 2.0)
        wts[f] = float(np.log(pf1 / pf0))

    # correlation clusters, for the shrunk variant
    feats = [f for f in cuts if f in train]
    corr = train[feats].corr(method="spearman").abs().fillna(0.0)
    size = {f: float(max((corr[f] >= 0.6).sum(), 1)) for f in feats}
    return cuts, wts, size


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--barrier", type=float, default=0.20)
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--sample", type=int, default=25000)
    ap.add_argument("--top-k", type=int, default=3, help="picks per day")
    ap.add_argument("--out", default="ensemble_tune.csv")
    a = ap.parse_args()

    df = pd.read_parquet(DATA_DIR / "ml_dataset_depth_all.parquet")
    if len(df) > a.sample:
        df = df.sample(a.sample, random_state=1)
    df = df.sort_values("ts").reset_index(drop=True)
    print(f"{len(df):,} spike-days | +/-{a.barrier:.0%} / {a.days}d", flush=True)

    y = outcomes(df, a.barrier, a.days)
    df["Y"] = y
    df = df[np.isfinite(df["Y"])].reset_index(drop=True)
    y = df["Y"].to_numpy()
    print(f"{len(df):,} with an outcome | base {y.mean()*100:.2f}%\n", flush=True)

    df["q"] = df["day"].dt.to_period("Q").astype(str)
    quarters = sorted(df["q"].unique())
    grid = [0.10, 0.15, 0.20, 0.25, 0.30, 0.40]

    rows = []
    for i, q in enumerate(quarters):
        if i < 2:                                   # need history to fit on
            continue
        tr = df[df["q"] < q]
        te = df[df["q"] == q].copy()
        if len(tr) < 3000 or len(te) < 300:
            continue
        ytr = tr["Y"].to_numpy()
        yte = te["Y"].to_numpy()
        base = yte.mean() * 100

        for name, tune in (("COUNT", False), ("TUNED", True)):
            cuts, wts, size = fit(tr, ytr, grid, tune)
            F = fire_matrix(te, cuts)
            n_fire = F.sum(axis=1).to_numpy()
            w_arr = np.array([wts.get(c, 0.0) for c in F.columns])
            s_arr = np.array([size.get(c, 1.0) for c in F.columns])
            Fv = F.to_numpy().astype(float)
            nb = Fv @ w_arr
            nbs = Fv @ (w_arr / s_arr)

            variants = {f"{name}": n_fire}
            if tune:
                variants["NB"] = nb
                variants["NB_shrunk"] = nbs

            for vname, score in variants.items():
                te["_s"] = score
                # top-K per day, the way the live picker actually selects
                pick = (te.sort_values("_s", ascending=False)
                          .groupby("day").head(a.top_k))
                rows.append({"quarter": q, "variant": vname, "n_test": len(te),
                             "base%": base, "n_pick": len(pick),
                             "pick%": pick["Y"].mean() * 100,
                             "edge_pp": pick["Y"].mean() * 100 - base})
        print(f"  {q} done  (test n={len(te):,}, base {base:.1f}%)", flush=True)

    r = pd.DataFrame(rows)
    if r.empty:
        sys.exit("no folds produced results")
    r.to_csv(OUT_DIR / a.out, index=False)

    print("\nPER-QUARTER EDGE (pp over that quarter's base), top-%d per day"
          % a.top_k)
    piv = r.pivot_table(index="quarter", columns="variant", values="edge_pp")
    print(piv.to_string(float_format=lambda v: f"{v:+.2f}"))

    print("\nSUMMARY")
    for v, g in r.groupby("variant"):
        e = g["edge_pp"]
        se = e.std(ddof=1) / np.sqrt(len(e)) if len(e) > 1 else np.nan
        print(f"  {v:<10} mean edge {e.mean():+6.2f}pp  "
              f"(se {se:4.2f})  positive {int((e>0).sum())}/{len(e)} quarters  "
              f"| hit {g['pick%'].mean():5.2f}% vs base {g['base%'].mean():5.2f}%")

    # Fit once on everything and persist, so the live picker uses the same
    # weights this experiment validated rather than re-deriving them.
    cuts, wts, size = fit(df, y, grid, tune=False)
    import json
    w_out = {f: {"cut": cuts[f], "weight": wts[f],
                 "cluster": size.get(f, 1.0),
                 "weight_shrunk": wts[f] / size.get(f, 1.0)}
             for f in cuts}
    meta = {"barrier": a.barrier, "days": a.days, "top_k": a.top_k,
            "n_events": int(len(df)), "base_pct": float(y.mean() * 100),
            "quarters": len(quarters), "side": CONDITIONS}
    wp = OUT_DIR / f"ensemble_weights_{int(a.barrier*100)}_{a.days}d.json"
    wp.write_text(json.dumps({"meta": meta, "conditions": w_out}, indent=2))
    print(f"\nfitted weights -> {wp}")

    best = r.groupby("variant")["edge_pp"].mean().idxmax()
    cnt = r[r.variant == "COUNT"]["edge_pp"].mean()
    bst = r[r.variant == best]["edge_pp"].mean()
    print(f"\nbest variant: {best} ({bst:+.2f}pp vs COUNT {cnt:+.2f}pp)")
    if best != "COUNT" and bst - cnt < 1.0:
        print("  margin under 1pp — not a real improvement over counting")
    print(f"-> {OUT_DIR / a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
