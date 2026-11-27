#!/usr/bin/env python3
"""
What is a spike actually MADE of? Whale, swarm, sweep, or liquidation.

    python research/features/spike_anatomy.py

Not "what caused it" in the sense of an upstream trigger -- that is settled and
the answer is nothing observable: spot fires the same minute 77% of the time,
announcements cover 0.5%, 86% are solo, 97% happen with BTC flat.

This is the different question: what does the order flow INSIDE the spike
minute look like, and do the shapes behave differently afterwards. Measured
from aggTrades, which carry per-trade dollar size, the aggressor side, and the
raw-fill range each aggregate spans.

  whale        one or few prints dominate the minute's volume
  swarm        many small prints, no single one matters
  sweep        single aggregates spanning many raw fills -- someone walked
               the book rather than resting
  liquidation  a forced-liquidation print lands in the same minute
  one-sided    aggressor flow heavily buy or heavily sell

The reason to care is selection, not curiosity. 29 of the losing live trades
timed out with a median peak of +4.3% -- they were never candidates. If a shape
tells those apart from real movers at spike time, that is the first lead in a
while pointed at an identified failure.
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import glob
import warnings

import numpy as np
import pandas as pd

from improve_models import wilson
from vss.config import OUT_DIR

warnings.filterwarnings("ignore")
MIN_MS = 60_000


def liq_index() -> dict:
    """{(symbol, minute_ts): liquidated usd} from the research recorder."""
    out = {}
    for p in glob.glob("data/live_research/liquidations/**/*.parquet", recursive=True):
        try:
            d = pd.read_parquet(p)
        except Exception:                                       # noqa: BLE001
            continue
        if d.empty or "ts" not in d:
            continue
        d["m"] = (d.ts // MIN_MS) * MIN_MS
        d["usd"] = d.price.astype(float) * d.qty.astype(float)
        for (s, m), v in d.groupby(["symbol", "m"]).usd.sum().items():
            out[(s, int(m))] = out.get((s, int(m)), 0.0) + float(v)
    return out


def main() -> int:
    P = pd.read_csv(OUT_DIR / "prespike50.csv")
    P["date"] = pd.to_datetime(P.ts, unit="ms").dt.strftime("%Y-%m-%d")
    P["peak"] = P.max_gain.clip(lower=0.0)
    LQ = liq_index()
    print(f"liquidation minutes indexed: {len(LQ)}")

    rows = []
    groups = list(P.groupby(["symbol", "date"]))
    for n, ((sym, date), g) in enumerate(groups, 1):
        f = f"data/aggtrades/um/{sym}/{date}.parquet"
        try:
            d = pd.read_parquet(f, columns=["transact_time", "usd", "quantity",
                                            "is_buyer_maker", "first_trade_id",
                                            "last_trade_id"])
        except Exception:                                       # noqa: BLE001
            continue
        if d.empty:
            continue
        d["m"] = (d.transact_time // MIN_MS) * MIN_MS
        for r in g.itertuples():
            w = d[d.m == int(r.ts)]
            if len(w) < 3:
                continue
            usd = w.usd.to_numpy(float)
            tot = usd.sum()
            if tot <= 0:
                continue
            fills = (w.last_trade_id - w.first_trade_id + 1).to_numpy(float)
            buy = usd[~w.is_buyer_maker.to_numpy(bool)].sum()
            rows.append({
                "symbol": sym, "ts": int(r.ts), "peak": float(r.peak),
                "n_prints": int(len(w)),
                "top1": float(usd.max()/tot),
                "top5": float(np.sort(usd)[-5:].sum()/tot),
                "med_usd": float(np.median(usd)),
                "max_usd": float(usd.max()),
                "buy_share": float(buy/tot),
                "fills_per_print": float(fills.mean()),
                "max_fills": float(fills.max()),
                "liq_usd": float(LQ.get((sym, int(r.ts)), 0.0)),
                "qv": float(r.qv),
            })
        if n % 2000 == 0:
            print(f"  {n}/{len(groups)} symbol-days, {len(rows)} spikes", flush=True)
    A = pd.DataFrame(rows)
    A.to_parquet(OUT_DIR / "spike_anatomy.parquet")
    print(f"\n{len(A)} spikes with trade-level anatomy\n")

    # taxonomy: first matching label wins, so the classes are exclusive
    A["liq"] = A.liq_usd > 0.05*A.qv
    A["whale"] = A.top1 >= 0.25
    A["sweep"] = (~A.whale) & (A.max_fills >= 20)
    A["swarm"] = (~A.whale) & (~A.sweep) & (A.n_prints >= A.n_prints.median())
    def lab(r):
        if r.liq:
            return "liquidation"
        if r.whale:
            return "whale"
        if r.sweep:
            return "sweep"
        if r.swarm:
            return "swarm"
        return "ordinary"
    A["kind"] = A.apply(lab, axis=1)

    print("=== what spikes are made of ===")
    print(f"  {'shape':<13}{'n':>6}{'share':>8}{'med peak':>10}{'>=10%':>8}{'>=20%':>8}   wilson(>=10%)")
    for k, g in A.groupby("kind"):
        kk = int((g.peak >= .10).sum()); lo, hi = wilson(kk, len(g))
        print(f"  {k:<13}{len(g):>6}{len(g)/len(A):>7.0%}{g.peak.median()*100:>9.1f}%"
              f"{(g.peak>=.10).mean()*100:>7.1f}%{(g.peak>=.20).mean()*100:>7.1f}%   [{lo:.0%},{hi:.0%}]")
    print()
    print("=== the never-movers: do the shapes separate them? ===")
    A["dud"] = A.peak < 0.05
    print(f"  {'shape':<13}{'n':>6}{'never cleared +5%':>20}")
    for k, g in A.groupby("kind"):
        print(f"  {k:<13}{len(g):>6}{g.dud.mean()*100:>19.0f}%")
    print(f"  {'(all)':<13}{len(A):>6}{A.dud.mean()*100:>19.0f}%")
    print()
    print("=== continuous: does any single measure rank outcomes? ===")
    from scipy.stats import spearmanr
    for c in ("top1", "top5", "n_prints", "med_usd", "buy_share", "fills_per_print", "liq_usd"):
        rho, p = spearmanr(A[c], A.peak)
        print(f"  {c:<16} spearman {rho:+.3f}  p={p:.1e}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
