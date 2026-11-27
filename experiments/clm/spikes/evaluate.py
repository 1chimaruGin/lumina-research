#!/usr/bin/env python3
"""
Does the fine-tuned CLM head beat the in-house scorer on spikes it never saw?

    cd ~/LuminaV2/experiments/clm && .venv/bin/python spikes/evaluate.py

For each walk-forward fold (train on months < M, test on month M) this scores
every test spike with three things, all out of sample:

  clm_ft    the fine-tuned head      (spikes/runs/fold_<M>/best_head.pt)
  clm_ref   the untouched reference head, zero-shot  (the "before" picture)
  scorer    market-intel's causal percentile on the same row  (the bar to clear)

and judges them on what is actually traded -- the +10% / -5% first-touch rule:

  * AUC of the score against WIN
  * EV per trade when each score picks the same number of trades per day
    (the comparison that killed every filter that only raised the base rate)
  * a day-level bootstrap of the EV difference clm_ft - scorer, pooled over
    folds, because spikes inside a day are not independent

Probabilities are computed straight from the cached encoder embeddings the
trainer used, through the same logits() the trainer evaluates with, so this
measures the head and nothing else.
"""
from __future__ import annotations

import hashlib
import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import torch
import torch.nn.functional as F

from clm.heads import make_head
from clm.schema import build_pairs

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from common import FOLDS, QID, QUESTION                          # noqa: E402

DAY = 86_400_000
REF = Path.home() / ".cache" / "clm" / "CLM_v0.1-8B.pt"


def load_cache() -> dict[str, np.ndarray]:
    fs = sorted((HERE / "embeddings").glob("*.npz"))
    if not fs:
        raise SystemExit("no embedding cache in spikes/embeddings -- train a fold first")
    out = {}
    for f in fs:
        z = np.load(f)
        out.update(zip(z["keys"].tolist(), z["vecs"]))
    return out


def heads(ckpt: Path):
    ck = torch.load(ckpt, map_location="cpu", weights_only=False)
    c = ck["cfg"]
    mk = lambda: make_head(c["width"], c["depth"], c.get("projection_dim", 512), c.get("activation", "gelu"),  # noqa: E731
                           c.get("layernorm", True), c.get("residual", False), c.get("hidden_size", 4096))
    sh, ah = mk(), mk()
    sh.load_state_dict(ck["state_head"]); ah.load_state_dict(ck["action_head"])
    sh.eval(); ah.eval()
    return sh, ah, float(torch.as_tensor(ck["logit_scale"]).float().exp().clamp(max=100.0)), ck.get("epoch")


@torch.no_grad()
def p_win(rows: pd.DataFrame, cache: dict, ckpt: Path) -> np.ndarray:
    sh, ah, scale, _ = heads(ckpt)
    key = lambda t: hashlib.sha1(t.encode()).hexdigest()        # noqa: E731
    stexts, cands = [], None
    for st in rows.state:
        stext, keys, cs = build_pairs(st, QUESTION)[QID]
        stexts.append(stext); cands = cands or (keys, cs)
    keys, cs = cands
    q = torch.tensor(np.stack([cache[key(t)] for t in stexts]), dtype=torch.float32)
    c = torch.tensor(np.stack([cache[key(t)] for t in cs]), dtype=torch.float32)
    zq = F.normalize(sh(q), dim=-1)
    zc = F.normalize(ah(c), dim=-1)
    lg = scale * zq @ zc.t()
    return torch.softmax(lg, -1)[:, keys.index("win")].numpy()


def auc(s, y) -> float:
    s, y = np.asarray(s, float), np.asarray(y, int)
    r = pd.Series(s).rank().to_numpy()
    n1, n0 = y.sum(), len(y) - y.sum()
    return float((r[y == 1].sum() - n1*(n1 + 1)/2)/(n1*n0)) if n1 and n0 else float("nan")


def topk_ev(g: pd.DataFrame, col: str, per_day: float) -> tuple[float, float, int]:
    k = int(round(per_day*g.day.nunique()))
    if k < 10 or k > len(g):
        return (float("nan"),)*2 + (k,)
    t = g.nlargest(k, col)
    return float(t.ev.mean()), float(t.win.mean()), k


def boot_diff(G: pd.DataFrame, a: str, b: str, per_day: float, n: int = 2000) -> tuple:
    """Resample DAYS within each fold, rank within each fold, pool. -> (mean, lo, hi)."""
    rng = np.random.default_rng(0)
    folds = {m: (g, g.day.unique()) for m, g in G.groupby("fold")}
    diffs = []
    for _ in range(n):
        ea, eb, na = 0.0, 0.0, 0
        for g, days in folds.values():
            pick = rng.choice(days, len(days), replace=True)
            s = pd.concat([g[g.day == d] for d in pick], ignore_index=True)
            k = int(round(per_day*len(pick)))
            if k < 1 or k > len(s):
                continue
            ea += s.nlargest(k, a).ev.sum(); eb += s.nlargest(k, b).ev.sum(); na += k
        if na:
            diffs.append((eb - ea)/na)
    d = np.array(diffs)
    return float(d.mean()), float(np.percentile(d, 2.5)), float(np.percentile(d, 97.5))


def main() -> int:
    cache = load_cache()
    meta = pd.read_parquet(HERE / "data" / "meta.parquet")
    parts = []
    for M in FOLDS:
        ck = HERE / "runs" / f"fold_{M}" / "best_head.pt"
        te = pd.read_parquet(HERE / "data" / f"fold_{M}" / "spike" / "test.parquet")
        if not ck.exists():
            print(f"fold {M}: no checkpoint yet -- skipped"); continue
        missing = sum(hashlib.sha1(build_pairs(s, QUESTION)[QID][0].encode()).hexdigest() not in cache
                      for s in te.state)
        if missing:
            print(f"fold {M}: {missing} test states not embedded -- skipped"); continue
        g = te[["id", "state"]].merge(meta, on="id")
        g["clm_ft"] = p_win(g, cache, ck)
        g["clm_ref"] = p_win(g, cache, REF)
        g["scorer"] = g.bench
        g["day"] = g.ts // DAY
        g["fold"] = M
        g["ep"] = heads(ck)[3]
        parts.append(g)
    if not parts:
        return 1
    G = pd.concat(parts, ignore_index=True)

    print("=== per fold, out of sample ===")
    print(f"  {'fold':<9}{'n':>5}{'win%':>6}{'ep':>4} | {'AUC ft':>7}{'AUC ref':>8}{'AUC scorer':>11}"
          + "".join(f" | EV@{n}/d ft / scorer" for n in (1, 2, 4)))
    for M, g in G.groupby("fold"):
        cells = ""
        for n in (1, 2, 4):
            a, _, k = topk_ev(g, "clm_ft", n); b, _, _ = topk_ev(g, "scorer", n)
            cells += f" | {a*100:+6.2f}% / {b*100:+6.2f}% (k={k})"
        print(f"  {M:<9}{len(g):>5}{g.win.mean()*100:>5.1f}%{int(g.ep.iloc[0]):>4} | "
              f"{auc(g.clm_ft, g.win):>7.3f}{auc(g.clm_ref, g.win):>8.3f}{auc(g.scorer, g.win):>11.3f}{cells}")

    print(f"\n=== pooled over {G.fold.nunique()} folds, {len(G):,} spikes, base win {G.win.mean()*100:.1f}%, "
          f"base EV {G.ev.mean()*100:+.2f}% ===")
    print(f"  AUC   fine-tuned {auc(G.clm_ft, G.win):.3f}   reference {auc(G.clm_ref, G.win):.3f}   "
          f"scorer {auc(G.scorer, G.win):.3f}")
    print(f"  corr(fine-tuned, scorer) = {G[['clm_ft','scorer']].corr(method='spearman').iloc[0,1]:+.3f}  "
          f"(near 1 = it learned the same thing; near 0 = something different)")
    for n in (1, 2, 4):
        rows = []
        for col in ("clm_ft", "clm_ref", "scorer"):
            ev = w = kk = 0.0
            for _, g in G.groupby("fold"):
                a, b, k = topk_ev(g, col, n)
                if math.isfinite(a):
                    ev += a*k; w += b*k; kk += k
            rows.append(f"{col} {ev/kk*100:+.2f}% (win {w/kk*100:.0f}%)" if kk else f"{col} -")
        m, lo, hi = boot_diff(G, "scorer", "clm_ft", n)
        v = ("FINE-TUNED BEATS SCORER" if lo > 0 else "scorer beats fine-tuned" if hi < 0
             else "cannot tell apart")
        print(f"  {n}/day: " + "   ".join(rows) + f"\n         ft - scorer {m*100:+.2f}pp [{lo*100:+.2f}, {hi*100:+.2f}]  {v}")
    G[["id", "fold", "ts", "win", "ev", "scorer", "clm_ft", "clm_ref"]].to_parquet(HERE / "runs" / "scores.parquet")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
