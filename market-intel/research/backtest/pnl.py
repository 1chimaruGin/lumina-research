#!/usr/bin/env python3
"""
What each configuration would actually have made.

    python pnl.py --src year50_all --top 5 --sl 0.05

Hit rates hide the thing that pays. A configuration that reaches +5% only a
third of the time can still be the best one on the page if its winners run to
+40 while its losers are all cut at -5, and no amount of "33.1% versus 35.4%"
will show that. So this trades them.

Every day, each configuration takes its top N spikes. Entry is the reference
price the rest of the project uses -- the mid of the 1-minute candle after the
spike -- and the stop sits at -5% from there.

The one thing that makes this exact rather than a guess: the scan stores
`worst_pre`, the lowest low BEFORE the peak. So whether the stop was hit on the
way up is a fact in the data, not an assumption about ordering. If worst_pre is
below the stop, the trade was stopped out; if it is not, the peak was reachable.
That single column is what separates this from the usual backtest that quietly
lets you sell the high after surviving a drawdown you never actually survived.

Four exits are run side by side, because "assume we get the peak" is an upper
bound and should be labelled as one:

  PEAK    stop at -5%, otherwise sell the exact high of the next 24h.
          Unknowable in advance. This is the ceiling, not a strategy.
  TP n%   stop at -5%, otherwise sell the first touch of +10/20/30/40%,
          and if that never comes, the +24h close.
  CLOSE   stop at -5%, otherwise hold to the +24h close.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from vss.config import OUT_DIR                                 # noqa: E402
from configs import CONFIGS                                    # noqa: E402

INF = float("inf")
VE = [0, 3e5, 8e5, 1e6, 1.5e6, INF]
VL = ["$0–300K", "$300–800K", "$800K–1M", "$1M–1.5M", "$1.5M+"]
TPS = [0.10, 0.20, 0.30, 0.40]


def returns(g: pd.DataFrame, sl: float, cost: float):
    """Gross-of-nothing per-trade returns for every exit rule, as columns.

    `stopped_early` is the honest part. The stop is hit before the peak only if
    the trough that PRECEDES the peak breaks it. A trade whose drawdown came
    after the high was never stopped on the way up, and is not treated as if it
    were.
    """
    early = g.worst_pre <= -sl            # stop hit on the way to the high
    ever = g.min_draw <= -sl              # stop hit at some point in 24h
    out = {}
    out["PEAK"] = np.where(early, -sl, g.max_gain)
    for tp in TPS:
        reach = (g.max_gain >= tp) & ~early      # TP touched before any stop
        # never reached TP: stopped if the low ever broke it, else the close
        rest = np.where(ever, -sl, g.end_ret)
        out[f"TP{int(tp*100)}"] = np.where(reach, tp, rest)
    out["CLOSE"] = np.where(ever, -sl, g.end_ret)
    return {k: np.asarray(v, dtype=float) - cost for k, v in out.items()}


def curve(r: np.ndarray, stake: float):
    """Flat-stake equity curve and its worst peak-to-trough, in dollars."""
    eq = np.cumsum(r*stake)
    peak = np.maximum.accumulate(np.concatenate([[0.0], eq]))[1:]
    return float(eq[-1]) if len(eq) else 0.0, float((eq - peak).min()) if len(eq) else 0.0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default="year50_all")
    ap.add_argument("--top", type=int, default=5)
    ap.add_argument("--sl", type=float, default=0.05)
    ap.add_argument("--stake", type=float, default=100.0)
    ap.add_argument("--cost", type=float, default=0.0012,
                    help="round-trip cost as a fraction: taker both sides plus "
                         "slippage. 0.0012 = 12 bp.")
    ap.add_argument("--rank", default="r1", choices=["r1", "qv", "r5"])
    ap.add_argument("--out", default="pnl")
    a = ap.parse_args()

    d = pd.read_csv(OUT_DIR / f"{a.src}.csv")
    d = d[d.max_gain.notna()].copy()
    t = pd.to_datetime(d.ts, unit="ms", utc=True)
    d["date"] = t.dt.strftime("%Y-%m-%d")
    d = d.sort_values("ts").reset_index(drop=True)
    half = d.ts.quantile(0.5)
    d["half"] = np.where(d.ts <= half, "H1", "H2")
    d["vb"] = pd.cut(d.qv, VE, labels=VL, right=False)
    d["cfg"] = ""
    for cid, _, _, (l5, h5), (l1, h1_), _ in CONFIGS:
        if cid == "D":
            continue
        d.loc[(d.r5 >= l5) & (d.r5 < h5) & (d.r1 >= l1) & (d.r1 < h1_), "cfg"] = cid

    RULES = ["PEAK"] + [f"TP{int(x*100)}" for x in TPS] + ["CLOSE"]

    def run(sel: pd.DataFrame, label, note="", **extra):
        """Top-N per day inside this universe, then traded."""
        if sel.empty:
            return None
        g = (sel.sort_values(a.rank, ascending=False)
                .groupby("date", group_keys=False).head(a.top)
                .sort_values("ts"))
        n = len(g)
        if n < 30:
            return None
        R = returns(g, a.sl, a.cost)
        ever_ = (g.min_draw <= -a.sl).values
        gross = returns(g, a.sl, 0.0)
        row = {"label": label, "note": note, "n": n,
               "peak_med": float(g.peak_min.median()),
               "peak_fast": float((g.peak_min <= 5).mean()),
               "peak_hour": float((g.peak_min <= 60).mean()),
               "stopped": float((g.worst_pre <= -a.sl).mean()),
               "days": int(g.date.nunique()),
               "per_day": n/int(g.date.nunique()),
               "med_qv": float(g.qv.median()),
               "big": {f"p{int(x*100)}": float((g.max_gain >= x).mean())
                       for x in TPS},
               "rules": {}}
        for k in RULES:
            r = R[k]
            tot, mdd = curve(r, a.stake)
            top5 = np.sort(r)[::-1][:max(1, int(0.05*n))]
            row["rules"][k] = {
                "mean": float(r.mean()), "med": float(np.median(r)),
                "win": float((r > 0).mean()), "total": tot, "mdd": mdd,
                "best": float(r.max()), "worst": float(r.min()),
                "conc": float(top5.sum()*a.stake/tot) if tot > 0 else float("nan"),
                "h1": float(r[(g.half == "H1").values].mean()),
                "h2": float(r[(g.half == "H2").values].mean()),
                "tot_h2": curve(r[(g.half == "H2").values], a.stake)[0],
                # The round-trip cost at which this rule breaks even. Below the
                # line you are paying the exchange to run it.
                "be": float(gross[k].mean()),
                # TP rules are scored conservatively: a trade whose stop and
                # whose take-profit both lie before the peak is recorded as
                # stopped, because the order of the two is not in the data. The
                # optimistic reading of those same trades is the other bound.
                "opt": (float(np.where(g.max_gain >= float(k[2:])/100, float(k[2:])/100,
                                       np.where(ever_, -a.sl, g.end_ret)).mean()
                              - a.cost) if k.startswith("TP") else None),
                "amb": (int(((g.max_gain >= float(k[2:])/100)
                             & (g.worst_pre <= -a.sl)).sum())
                        if k.startswith("TP") else 0)}
        row.update(extra)
        return row

    rows = []
    for cid, fam, label, (l5, h5), (l1, h1_), note in CONFIGS:
        sel = (d if cid == "D" else d[d.cfg == cid])
        if cid == "D":
            sel = d[(d.r5 >= 100) & (d.r1 >= 100)]
        r = run(sel, label, note, id=cid, family=fam, control=(cid == "D"))
        if r:
            rows.append(r)

    vols = [r for r in
            (run(d[d.vb == v], v, id=v, family="Volume") for v in VL) if r]

    # the same universe the published pages use, for a like-for-like anchor
    prod = run(d[(d.r5 >= 100) & (d.r1 >= 100) & (d.qv >= 3e5)],
               "production: both ≥100× · ≥$300K", id="P", family="Anchor")
    # and the one condition that beat the target without worsening the downside
    best = run(d[(d.r5 >= 100) & (d.r1 >= 100) & (d.qv >= 8e5)],
               "both ≥100× · ≥$800K", id="V", family="Anchor")

    # What every rule is worth at a range of round-trip costs. Twelve basis
    # points is two taker fills and nothing else; on names that trade $300,000 in
    # their busiest minute, it is fiction.
    COSTS = [0.0, 0.0012, 0.0020, 0.0030, 0.0050]
    sens = []
    anch = d[(d.r5 >= 100) & (d.r1 >= 100)]
    gg = (anch.sort_values(a.rank, ascending=False)
              .groupby("date", group_keys=False).head(a.top).sort_values("ts"))
    G0 = returns(gg, a.sl, 0.0)
    for c in COSTS:
        sens.append({"cost": c,
                     "tot": {k: float((G0[k] - c).sum()*a.stake) for k in RULES}})

    payload = {"sens": sens, "costs": COSTS, "n_anchor": len(gg), "generated": pd.Timestamp.now(tz="UTC").isoformat(),
               "src": a.src, "top": a.top, "sl": a.sl, "stake": a.stake,
               "cost": a.cost, "rank": a.rank, "rules": RULES, "tps": TPS,
               "from": t.min().strftime("%Y-%m-%d"), "to": t.max().strftime("%Y-%m-%d"),
               "days": int(d.date.nunique()),
               "cut": pd.Timestamp(half, unit="ms", tz="UTC").strftime("%b %-d, %Y"),
               "configs": rows, "vols": vols,
               "anchors": [x for x in (prod, best) if x]}
    (OUT_DIR / f"{a.out}.json").write_text(
        json.dumps(payload, default=lambda o: o.item() if hasattr(o, "item") else str(o)))

    w = f"top {a.top}/day, SL -{a.sl:.0%}, ${a.stake:.0f}/trade, cost {a.cost*1e4:.0f}bp"
    print(f"{w}, ranked by {a.rank}\n")
    hdr = f"{'cfg':<4}{'configuration':<28}{'n':>6}{'/day':>6}"
    for k in RULES:
        hdr += f"{k:>9}"
    print(hdr)
    for r in rows + [None] + vols + [None] + payload["anchors"]:
        if r is None:
            print("-"*len(hdr))
            continue
        line = f"{r.get('id',''):<4}{r['label'][:27]:<28}{r['n']:>6,}{r['per_day']:>6.1f}"
        for k in RULES:
            line += f"{r['rules'][k]['total']:>+9,.0f}"
        print(line)
    print(f"\n(columns are total P&L in dollars on ${a.stake:.0f} flat stakes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
