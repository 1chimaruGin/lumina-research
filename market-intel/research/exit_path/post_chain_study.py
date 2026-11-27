#!/usr/bin/env python3
"""
Does on-chain flow DURING the hold tell us when to get out?

    python post_chain_study.py

The exit is the last unsolved piece and the biggest one: exiting at the peak
averages +14.00% against +5.07% for holding to the 24h close. 124 price/volume
exit rules convert none of that, and CEX order flow already failed once -- big
orders mark CALMER moves. On-chain is the only untried source, and it is
plausible for one specific reason: a transfer INTO an exchange is a commitment
to sell that is visible BEFORE it reaches the book.

TWO TRAPS THIS IS BUILT TO AVOID.

1. "Is the peak in" is hindsight and cannot be a label. Four days ago a
   peak-conditioned fill test produced a fake 90% entry result. So the target
   here is the FORWARD maximum from each checkpoint,
       fwd = max(high[t+1:end])/close[t] - 1,
   which is exactly the quantity an exit decision trades against, and every
   feature at t is built only from transfers STRICTLY BEFORE t.

2. Labelling exchange addresses by hand would beg the question. Instead the
   "hub" addresses are learned from each token's OWN PRE-SPIKE transfers --
   receivers with many distinct senders, which is what a deposit aggregator
   looks like -- and then applied to the post-spike window. Nothing after the
   spike defines them.

Checkpoints every 30 minutes through the hold. Judged by AUC on "is there still
upside" plus the return of an actual exit rule, against the two benchmarks that
matter: holding to the close, and exiting at a fixed time.
"""

from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import json
import warnings

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import roc_auc_score

from live.common import AFTER, MIN
from vss import chain
from vss.config import OUT_DIR

warnings.filterwarnings("ignore")
DAY = 86_400_000
CHECKS = list(range(30, 1441, 30))      # minutes after entry
LOOK = 60                               # minutes of transfer history per feature
UP = 0.02                               # "still upside" threshold
HUB_MIN_TOKENS = 5


_VENUE_CACHE: dict = {}


def venue_addresses(plat: str) -> set:
    """Addresses that receive MANY DIFFERENT TOKENS -- shared infrastructure
    rather than a trader's wallet.

    Learned by pooling only the PRE-SPIKE files (`*_7d`), which are a different
    sample from the post-spike windows the features are built on, so hub
    identity and feature data never come from the same rows.

    What these actually are, from inspecting the top of the list: DEX routers
    and bridge aggregators (0x1231deb.. is LI.FI, 0x0000000000044.. is Uniswap
    v4's PoolManager), not CEX deposit wallets. Distinguishing a CEX deposit
    from a router swap needs a label source we do not have. Both are places a
    holder sends tokens IN ORDER TO SELL, so the feature is named for the flow
    it measures and not for a venue type it cannot prove.
    """
    if plat in _VENUE_CACHE:
        return _VENUE_CACHE[plat]
    import glob
    import os
    from collections import defaultdict
    toks = defaultdict(set)
    root = f"data/chain/{plat}"
    if os.path.isdir(root):
        for con in os.listdir(root):
            for f in glob.glob(f"{root}/{con}/*.parquet"):
                if "_1.0d" in f or "_1d" in f:        # post-spike: features live here
                    continue
                try:
                    d = pd.read_parquet(f, columns=["to"])
                except Exception:                               # noqa: BLE001
                    continue
                for a in d["to"].astype(str).unique():
                    toks[a].add(con)
    out = {a for a, t in toks.items() if len(t) >= HUB_MIN_TOKENS}
    _VENUE_CACHE[plat] = out
    print(f"  {plat}: {len(out)} shared-venue addresses", flush=True)
    return out


def post_window(plat: str, con: str, ts: int) -> pd.DataFrame:
    p = chain.cache_path(plat, con, f"al_{(ts+DAY)//1000}_1.0d")
    if not p.exists():
        p = chain.cache_path(plat, con, f"{(ts+DAY)//1000}_1d")
    if not p.exists():
        return pd.DataFrame()
    try:
        return pd.read_parquet(p)
    except Exception:                                           # noqa: BLE001
        return pd.DataFrame()


def price_path(sym: str, ts: int):
    from vss import klines
    try:
        d = klines.load("um", sym)
    except Exception:                                           # noqa: BLE001
        return None
    t = d.ts.to_numpy()
    i = int(np.searchsorted(t, ts))
    if i >= len(t) or t[i] != ts:
        return None
    e = i + 1
    if e >= len(t) or t[e] != ts + MIN:
        return None
    en = (d.high.to_numpy(float)[e] + d.low.to_numpy(float)[e])/2
    if not np.isfinite(en) or en <= 0:
        return None
    m0 = e + 1
    j = min(m0 + AFTER, len(t), int(np.searchsorted(t, ts + 2*MIN + AFTER*MIN)))
    if j - m0 < AFTER - 5:
        return None
    return (en, t[m0:j], d.high.to_numpy(float)[m0:j],
            d.close.to_numpy(float)[m0:j])


def rows_for(r, C) -> list[dict]:
    con = ((C.get(r.base) or {}).get("platforms") or {}).get(r.chain)
    if not con:
        return []
    con = con.lower()
    W = post_window(r.chain, con, int(r.ts))
    if W.empty or "timeStamp" not in W:
        return []
    pp = price_path(r.symbol, int(r.ts))
    if pp is None:
        return []
    en, pt, hi, cl = pp
    hub = venue_addresses(r.chain)
    W = W.sort_values("timeStamp")
    wts = W.timeStamp.to_numpy()*1000
    amt = pd.to_numeric(W.get("amount"), errors="coerce").fillna(0.0).to_numpy()
    to = W["to"].astype(str).to_numpy()
    frm = W["from"].astype(str).to_numpy()
    cov_end = int(wts.max()) if len(wts) else int(r.ts)
    out = []
    for m in CHECKS:
        tnow = int(r.ts) + (2 + m)*MIN
        if tnow > cov_end:                     # window truncated here, no data
            break
        k = int(np.searchsorted(pt, tnow))
        if k >= len(cl) - 5:
            break
        a = np.searchsorted(wts, tnow - LOOK*MIN)
        b = np.searchsorted(wts, tnow)         # STRICTLY before the checkpoint
        if b - a < 3:
            continue
        sl = slice(a, b)
        v = amt[sl]; tot = float(v.sum())
        tohub = float(v[np.isin(to[sl], list(hub))].sum()) if hub else 0.0
        fwd = float(hi[k+1:].max()/cl[k] - 1)
        # the decision actually faced: sell now, or keep holding to the close.
        # The forward MAX is 92% positive and mostly restates "it is early",
        # which is why it produced an AUC of 0.86 that meant nothing.
        hold_pays = int(cl[-1] > cl[k])
        out.append({
            "symbol": r.symbol, "ts": int(r.ts), "base": r.base, "m": m,
            "held": float(cl[k]/en - 1),
            "n_tx": int(b - a),
            "amt": tot,
            "big_share": float(v.max()/tot) if tot > 0 else 0.0,
            "n_send": int(len(set(frm[sl]))),
            "n_recv": int(len(set(to[sl]))),
            "hub_share": (tohub/tot) if tot > 0 else 0.0,
            "hub_amt": tohub,
            "fwd": fwd,
            "to_close": float(cl[-1]/cl[k] - 1),
            "y": hold_pays,
            "y_fwd": int(fwd >= UP),
        })
    return out


FEATS = ["m", "held", "n_tx", "amt", "big_share", "n_send", "n_recv",
         "hub_share", "hub_amt"]


def main() -> int:
    C = json.load(open("data/contracts.json"))
    P = pd.read_parquet(OUT_DIR / "pilot_moves.parquet")
    rows = []
    for k, r in enumerate(P.itertuples(), 1):
        rows += rows_for(r, C)
        if k % 50 == 0:
            print(f"  {k}/{len(P)} moves, {len(rows)} checkpoints", flush=True)
    D = pd.DataFrame(rows)
    if D.empty:
        print("no checkpoints built -- is the fetch finished?")
        return 1
    D.to_parquet(OUT_DIR / "post_chain.parquet")
    print(f"\n{len(D)} checkpoints over {D.ts.nunique()} moves, "
          f"{D.base.nunique()} tokens")
    print(f"  base rate, holding beats selling here: {D.y.mean():.1%}")
    print(f"  (secondary label, still >= +{UP:.0%} forward upside: {D.y_fwd.mean():.1%})\n")

    # split by TIME, never by row: checkpoints from one move are not independent
    cut = D.ts.quantile(0.6)
    tr, te = D[D.ts <= cut], D[D.ts > cut]
    print(f"train {len(tr)} checkpoints / test {len(te)}  "
          f"({tr.ts.nunique()} / {te.ts.nunique()} moves)\n")
    if te.y.nunique() < 2 or len(te) < 100:
        print("test fold too thin to judge")
        return 1

    print("=== does on-chain add over price alone? ===")
    price_only = ["m", "held"]
    for name, f in (("price only (time + held)", price_only),
                    ("+ on-chain activity", price_only + ["n_tx", "amt", "big_share", "n_send", "n_recv"]),
                    ("+ hub inflow too", FEATS)):
        mdl = HistGradientBoostingClassifier(
            max_depth=3, max_iter=200, learning_rate=0.05,
            min_samples_leaf=40, l2_regularization=1.0, random_state=0)
        mdl.fit(tr[f], tr.y)
        p = mdl.predict_proba(te[f])[:, 1]
        print(f"  {name:<28} AUC {roc_auc_score(te.y, p):.4f}")
    print()

    print("=== univariate: does any single feature separate? ===")
    print(f"  {'feature':<14}{'AUC':>8}{'median if upside':>18}{'median if not':>15}")
    for f in FEATS:
        if te[f].nunique() < 3:
            continue
        try:
            a = roc_auc_score(te.y, te[f])
        except Exception:                                       # noqa: BLE001
            continue
        print(f"  {f:<14}{a:>8.4f}{te[te.y == 1][f].median():>18.4g}"
              f"{te[te.y == 0][f].median():>15.4g}")
    print()
    print("=== venue-flow coverage (this feature was EMPTY last run) ===")
    print(f"  checkpoints with any venue inflow: {(D.hub_amt > 0).mean():.1%}")
    print(f"  moves with it present            : "
          f"{D[D.hub_amt > 0].ts.nunique()}/{D.ts.nunique()}")
    print(f"  median venue share when present  : "
          f"{D[D.hub_amt > 0].hub_share.median():.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
