#!/usr/bin/env python3
"""
Maximise TOP-1 accuracy by selecting from the full eligible pool.

    python top1_max.py --pump 0.50 --days 7

Every experiment so far picked the best of TODAY's spikes — roughly 100
candidates. But the stated pattern is "spiked today OR in the last 3 days, then
pumps within the week", which makes the eligible pool about four times larger.
Choosing one name from 400 candidates is a strictly easier problem than choosing
one from 100, and it is also the problem actually described.

The bookkeeping that makes this honest:

    entry      the first bar after max(spike, start of decision day D) — never
               before the spike that justifies the pick
    outcome    measured forward from THAT entry, not from the old spike, so a
               coin that already ran for three days gets no credit for the run
    features   the spike-time features (all in the past), plus three that only
               exist once time has passed: how long since the spike, how far it
               has travelled since, and how deep it has pulled back
    horizon    still `days` from entry, so a stale candidate is not handed extra
               time to work

That last set is the interesting part: a coin three days past its spike and
still flat is a different animal from one three days past and grinding up, and
today-only selection cannot see that difference at all.

Scores are averaged over several GBM seeds, because a single tree ensemble on
this much noise moves a point or two on the seed alone.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sklearn.ensemble import HistGradientBoostingClassifier   # noqa: E402

from profit_eval import kl                                    # noqa: E402
from vss.config import DATA_DIR, OUT_DIR                      # noqa: E402

DROP = {"symbol", "day", "ts", "up_first", "pumped", "peak", "trough", "mult",
        "entry", "win", "q", "chain", "base", "excess_peak", "pumped_excess",
        "btc_fwd", "Y", "_r", "dday", "entry_px", "entry_i", "ix",
        "entry_ts"}


def build_pool(ev: pd.DataFrame, lookback: int, pump: float, dump: float,
               days: int) -> pd.DataFrame:
    """One row per (spike, decision-day) pair, with entry and outcome at D."""
    rows = []
    H = days * 1440
    for sym, grp in ev.groupby("symbol"):
        d = kl(sym)
        TS = d["ts"].to_numpy(); O = d["open"].to_numpy()
        HI = d["high"].to_numpy(); LO = d["low"].to_numpy()
        n = len(d)
        for ix, ts0 in zip(grp.index, grp["ts"].to_numpy()):
            i = int(np.searchsorted(TS, ts0))
            if i + 1 >= n:
                continue
            spike_px = O[i + 1]
            if not np.isfinite(spike_px) or spike_px <= 0:
                continue
            day0 = pd.Timestamp(ts0, unit="ms", tz="UTC").normalize()
            for k in range(lookback + 1):
                D = day0 + pd.Timedelta(days=k)
                d_ms = int(D.timestamp() * 1000)
                # enter at the first bar after the later of (spike, day start)
                e = int(np.searchsorted(TS, max(ts0, d_ms))) + 1
                if e + H >= n:
                    continue
                en = O[e]
                if not np.isfinite(en) or en <= 0:
                    continue
                hi = HI[e:e + H]; lo = LO[e:e + H]
                seg_lo = LO[i + 1:e] if e > i + 1 else np.array([en])
                rows.append({
                    "ix": ix, "symbol": sym, "dday": D, "entry_i": e,
                    "entry_px": en,
                    "age_since_spike": k,
                    "ret_since_spike": en / spike_px - 1.0,
                    "dd_since_spike": (float(seg_lo.min() / spike_px - 1.0)
                                       if len(seg_lo) else 0.0),
                    "Y": 1.0 if (hi >= en * (1 + pump)).any() else 0.0,
                    "Ydump": 1.0 if (lo <= en * (1 - dump)).any() else 0.0,
                })
    return pd.DataFrame(rows)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pump", type=float, default=0.50)
    ap.add_argument("--dump", type=float, default=0.30)
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--lookback", type=int, default=3, help="spike age allowed")
    ap.add_argument("--sample", type=int, default=64000)
    ap.add_argument("--seeds", type=int, default=5)
    ap.add_argument("--out", default="top1_max.csv")
    a = ap.parse_args()

    df = pd.read_parquet(DATA_DIR / "ml_dataset_depth_all.parquet")
    if len(df) > a.sample:
        df = df.sample(a.sample, random_state=1)
    df = df.sort_values("ts").reset_index(drop=True)
    print(f"{len(df):,} spike events -> building pool "
          f"(spike age 0..{a.lookback} days)…", flush=True)

    pool = build_pool(df, a.lookback, a.pump, a.dump, a.days)
    feat_src = df.drop(columns=[c for c in ("Y",) if c in df.columns])
    P = pool.merge(feat_src, left_on="ix", right_index=True,
                   suffixes=("", "_ev"))
    P["q"] = P["dday"].dt.to_period("Q").astype(str)
    print(f"{len(P):,} (spike, day) candidates | {P['dday'].nunique()} days | "
          f"median {len(P)/max(P['dday'].nunique(),1):.0f} candidates/day")
    print(f"pool base rate: {P['Y'].mean()*100:.2f}%\n", flush=True)

    feats = [c for c in P.columns
             if c not in DROP and pd.api.types.is_numeric_dtype(P[c])
             and c != "Ydump"]
    print(f"{len(feats)} features (incl. age_since_spike, ret_since_spike, "
          f"dd_since_spike)\n", flush=True)

    quarters = sorted(P["q"].unique())
    picks_pool, picks_today, scored = [], [], []
    for i, q in enumerate(quarters):
        if i < 2:
            continue
        tr, te = P[P["q"] < q], P[P["q"] == q].copy()
        if len(tr) < 4000 or len(te) < 400:
            continue
        Xtr, ytr = tr[feats].to_numpy(dtype=float), tr["Y"].to_numpy()
        Xte = te[feats].to_numpy(dtype=float)
        ps = np.zeros(len(te))
        for s in range(a.seeds):
            g = HistGradientBoostingClassifier(
                max_iter=300, learning_rate=0.06, max_leaf_nodes=31,
                min_samples_leaf=60, l2_regularization=1.0,
                early_stopping=True, validation_fraction=0.15, random_state=s)
            g.fit(Xtr, ytr)
            ps += g.predict_proba(Xte)[:, 1]
        te["_p"] = ps / a.seeds
        scored.append(te[["symbol", "dday", "q", "_p", "Y", "Ydump",
                          "age_since_spike", "ret_since_spike",
                          "entry_px"]].copy())
        srt = te.sort_values("_p", ascending=False)
        picks_pool.append(srt.groupby("dday").head(1))
        # today-only comparison: same model, pool restricted to fresh spikes
        fresh = srt[srt["age_since_spike"] == 0]
        picks_today.append(fresh.groupby("dday").head(1))
        print(f"  {q} fitted (train {len(tr):,} / test {len(te):,})", flush=True)

    A = pd.concat(picks_pool).reset_index(drop=True)
    B = pd.concat(picks_today).reset_index(drop=True)
    A.to_csv(OUT_DIR / a.out, index=False)
    # persist EVERY scored candidate, so confidence thresholds can be studied
    # without refitting — the fit is the expensive part, not the analysis.
    pd.concat(scored).reset_index(drop=True).to_parquet(
        OUT_DIR / "top1_scored_pool_noix.parquet", index=False)

    rng = np.random.default_rng(7)

    def rep(label, X):
        y = X["Y"].to_numpy()
        bs = y[rng.integers(0, len(y), size=(4000, len(y)))].mean(axis=1)
        lo, hi = np.percentile(bs, 2.5) * 100, np.percentile(bs, 97.5) * 100
        qg = X.groupby("q")["Y"].mean()
        print(f"{label:<26}{len(X):>6}{y.mean()*100:>8.1f}%"
              f"{f'[{lo:.1f}, {hi:.1f}]':>16}{X['Ydump'].mean()*100:>8.1f}%"
              f"{f'{int((qg>qg.mean()*0).sum())}/{len(qg)}':>7}")
        return y.mean() * 100

    print(f"\nTOP-1 ACCURACY — reaches +{a.pump:.0%} within {a.days}d of entry")
    print(f"{'selection':<26}{'n':>6}{'acc%':>9}{'95% CI':>16}"
          f"{'dumped%':>9}{'qtrs':>7}")
    t = rep("today's spikes only", B)
    p = rep(f"pool: spike age 0-{a.lookback}d", A)
    print(f"\npool base rate {P['Y'].mean()*100:.2f}%  ->  "
          f"top-1 lift {p/max(P['Y'].mean()*100,1e-9):.2f}x")
    print(f"widening the pool moved top-1 accuracy {p-t:+.1f}pp")

    print(f"\nby spike age of the CHOSEN coin")
    for k, g in A.groupby("age_since_spike"):
        print(f"  age {int(k)}d  chosen {len(g):>4} times "
              f"({100*len(g)/len(A):>4.1f}%)  acc {g['Y'].mean()*100:5.1f}%")

    print(f"\nby model confidence decile (does it know when it is right?)")
    A["dec"] = pd.qcut(A["_p"], 5, labels=False, duplicates="drop")
    for k, g in A.groupby("dec"):
        print(f"  quintile {int(k)+1}  n={len(g):>4}  acc {g['Y'].mean()*100:5.1f}%"
              f"  mean p={g['_p'].mean():.3f}")
    print(f"-> {OUT_DIR / a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
