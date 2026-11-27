#!/usr/bin/env python3
"""
The post-scorer gate, judged per band at equal trades.

    cd ~/LuminaV2/experiments/clm && .venv/bin/python spikes/gate_eval.py

Four arms, all walk-forward (train on months < M, test on month M), all scored
on the same test spikes:

  scorer     the in-house causal percentile -- the bar to clear
  gbm_base   gradient boosting on the scorer's 39 inputs + its percentile
             (a re-fit of what the scorer knows; controls for model class)
  gbm_new    gbm_base + the NEW information as numbers (track record, burst,
             regime, BTC). gbm_new - gbm_base = what the information is worth
             to a tree model.
  clm_gate   CLM heads fine-tuned on the prose that carries the same new
             information. clm_gate - gbm_new = what CLM adds beyond the
             information itself.

Inside each band (0.85-0.89, 0.90-0.94, 0.95+) and pooled >=0.85, each arm
picks the top 50% and top 25% of that band-month's spikes; EV and win rate of
the picks are compared with the scorer's own top picks at the same count, with
a day-level bootstrap pooled over the three test months. The "veto" view --
gate says take when p > 0.5 -- is reported too.

Sample sizes are small per band (30-60 spikes per month). Only a large effect
can show per band; the pooled row is where a modest one would.
"""
from __future__ import annotations

import hashlib
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import torch
import torch.nn.functional as F

from clm.schema import build_pairs

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from common import FOLDS, GATE_QID, GATE_QUESTION, NEWNUM        # noqa: E402
from evaluate import auc, heads                                  # noqa: E402

sys.path.insert(0, "/home/kyi/LuminaV2/market-intel")
from predict5 import FEATS                                       # noqa: E402

DATA = HERE / "data_gate"
BANDS = ("0.85-0.89", "0.90-0.94", "0.95+")
FRACS = (0.5, 0.25)
GBM = dict(max_depth=3, max_iter=300, learning_rate=0.04, min_samples_leaf=40, l2_regularization=1.0, random_state=0)


def load_cache() -> dict:
    out = {}
    for f in sorted((HERE / "embeddings_gate").glob("*.npz")):
        z = np.load(f); out.update(zip(z["keys"].tolist(), z["vecs"]))
    if not out:
        raise SystemExit("no embeddings in spikes/embeddings_gate -- train a fold first")
    return out


@torch.no_grad()
def clm_p_take(states: pd.Series, cache: dict, ckpt: Path) -> np.ndarray:
    sh, ah, scale, _ = heads(ckpt)
    key = lambda t: hashlib.sha1(t.encode()).hexdigest()        # noqa: E731
    pairs = [build_pairs(s, GATE_QUESTION)[GATE_QID] for s in states]
    keys, cands = pairs[0][1], pairs[0][2]
    q = torch.tensor(np.stack([cache[key(p[0])] for p in pairs]), dtype=torch.float32)
    c = torch.tensor(np.stack([cache[key(t)] for t in cands]), dtype=torch.float32)
    lg = scale * F.normalize(sh(q), dim=-1) @ F.normalize(ah(c), dim=-1).t()
    return torch.softmax(lg, -1)[:, keys.index("take")].numpy()


def gbm_fit_predict(N: pd.DataFrame, M: str, cols: list[str]) -> np.ndarray:
    from sklearn.ensemble import HistGradientBoostingClassifier
    tr, te = N[N.month < M], N[N.month == M]
    m = HistGradientBoostingClassifier(**GBM).fit(tr[cols].astype(float), tr.win)
    return m.predict_proba(te[cols].astype(float))[:, 1]


def pick_stats(g: pd.DataFrame, col: str, frac: float):
    """Top-frac picks per fold-month inside this band: (ev_mean, win_mean, n_picks)."""
    ev = w = n = 0.0
    for _, gm in g.groupby("fold"):
        k = max(1, int(round(frac*len(gm))))
        t = gm.nlargest(k, col); ev += t.ev.sum(); w += t.win.sum(); n += k
    return ev/n, w/n, int(n)


def boot(g: pd.DataFrame, a: str, b: str, frac: float, n: int = 2000):
    """Day bootstrap inside each fold-month, picks re-ranked per resample. -> mean, lo, hi of (b - a)."""
    rng = np.random.default_rng(0)
    folds = [(gm, gm.day.unique()) for _, gm in g.groupby("fold")]
    out = []
    for _ in range(n):
        ea = eb = nn = 0.0
        for gm, days in folds:
            s = pd.concat([gm[gm.day == d] for d in rng.choice(days, len(days), replace=True)], ignore_index=True)
            k = max(1, int(round(frac*len(s))))
            ea += s.nlargest(k, a).ev.sum(); eb += s.nlargest(k, b).ev.sum(); nn += k
        out.append((eb - ea)/nn)
    o = np.array(out); return float(o.mean()), float(np.percentile(o, 2.5)), float(np.percentile(o, 97.5))


def main() -> int:
    meta = pd.read_parquet(DATA / "meta.parquet")
    N = pd.read_parquet(DATA / "numeric.parquet")
    cache = load_cache()
    base_cols = FEATS + ["bench"]
    new_cols = FEATS + NEWNUM
    parts = []
    for M in FOLDS:
        ck = HERE / "runs_gate" / f"fold_{M}" / "best_head.pt"
        te = pd.read_parquet(DATA / f"fold_{M}" / "spike" / "test.parquet")
        g = te[["id", "state"]].merge(meta, on="id")
        g["scorer"] = g.bench
        tn = N[N.month == M].set_index("id").loc[g.id]
        g["gbm_base"] = gbm_fit_predict(N, M, base_cols)[pd.Index(N[N.month == M].id).get_indexer(g.id)]
        g["gbm_new"] = gbm_fit_predict(N, M, new_cols)[pd.Index(N[N.month == M].id).get_indexer(g.id)]
        g["clm_gate"] = clm_p_take(g.state, cache, ck) if ck.exists() else np.nan
        g["fold"] = M
        parts.append(g)
        print(f"fold {M}: {len(g):,} test spikes, clm head {'ok' if ck.exists() else 'MISSING'}")
    G = pd.concat(parts, ignore_index=True)
    arms = [a for a in ("scorer", "gbm_base", "gbm_new", "clm_gate") if G[a].notna().all()]

    print("\n=== AUC inside each band (pooled over Aug/Sep/Oct) ===")
    print(f"  {'band':<10}{'n':>5}{'win%':>6}" + "".join(f"{a:>10}" for a in arms))
    for b in BANDS + ("pooled>=.85",):
        g = G[G.band == b] if b in BANDS else G[G.band != "<0.85"]
        print(f"  {b:<10}{len(g):>5}{g.win.mean()*100:>5.1f}%" + "".join(f"{auc(g[a], g.win):>10.3f}" for a in arms))

    for frac in FRACS:
        print(f"\n=== top {int(frac*100)}% of each band-month: EV per trade / win rate, vs scorer at equal count ===")
        for b in BANDS + ("pooled>=.85",):
            g = G[G.band == b] if b in BANDS else G[G.band != "<0.85"]
            line = f"  {b:<10} base EV {g.ev.mean()*100:+5.2f}% | "
            for a in arms:
                ev, w, n = pick_stats(g, a, frac)
                line += f"{a} {ev*100:+5.2f}%/{w*100:2.0f}%  "
            print(line + f"(k={n})")
            for a in ("gbm_new", "clm_gate"):
                if a in arms:
                    m, lo, hi = boot(g, "scorer", a, frac)
                    v = "BEATS scorer" if lo > 0 else "loses" if hi < 0 else "cannot tell apart"
                    print(f"  {'':<10}   {a} - scorer {m*100:+.2f}pp [{lo*100:+.2f}, {hi*100:+.2f}]  {v}")

    if "clm_gate" in arms:
        print("\n=== veto view: CLM says TAKE when p(take) > 0.5 ===")
        for b in BANDS + ("pooled>=.85",):
            g = G[G.band == b] if b in BANDS else G[G.band != "<0.85"]
            t = g[g.clm_gate > 0.5]
            if len(t) == 0:
                print(f"  {b:<10} takes nothing"); continue
            k = len(t); sc = g.nlargest(k, "scorer")
            print(f"  {b:<10} takes {k}/{len(g)} ({k/len(g)*100:.0f}%)  EV {t.ev.mean()*100:+.2f}% win {t.win.mean()*100:.0f}%"
                  f"   | all of band EV {g.ev.mean()*100:+.2f}% win {g.win.mean()*100:.0f}%"
                  f"   | scorer's top {k}: EV {sc.ev.mean()*100:+.2f}% win {sc.win.mean()*100:.0f}%")
    G[["id", "fold", "band", "day", "win", "ev"] + arms].to_parquet(HERE / "runs_gate" / "scores.parquet")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
