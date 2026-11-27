#!/usr/bin/env python3
"""
Wait and watch: does post-spike confirmation beat deciding immediately?

    python delayed_entry.py --barrier 0.30 --days 7

Every experiment in this repo decides at spike+1 bar. That is the earliest
possible entry and therefore the best price — but it is also the moment of
minimum information. A real trader watches the next half hour first.

This is a genuinely different lever from anything else tried here. Feature
engineering rearranges what is already known at the spike; waiting ADDS
information that did not exist yet. The cost is a worse entry: if the coin runs
in the observation window you buy higher, and the barrier race restarts from
that higher price. So the test has to be honest about both sides —

    entry price   = open of the bar AFTER the observation window
    barrier race  = measured from THAT price, not the spike price
    horizon       = still `days` from entry, so no extra time is smuggled in

Confirmation features, measured strictly inside the window:

    conf_ret        price change over the window
    conf_hold       did it stay above the spike close
    conf_vol_ratio  volume in the window vs the spike bar itself
    conf_maxup      best gain seen during the window
    conf_maxdn      worst drawdown seen during the window
    conf_close_pos  where it closed within the window's range

If waiting helps, the end-to-end score at delay > 0 beats delay = 0 by more than
the entry-price penalty. If it does not, the penalty wins and immediate entry is
correct — which is itself worth knowing, because it would mean the market prices
the spike within minutes.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from vss import klines                                    # noqa: E402
from vss.config import DATA_DIR, OUT_DIR                  # noqa: E402

_C: dict[str, pd.DataFrame] = {}


def kl(sym: str) -> pd.DataFrame:
    if sym not in _C:
        if len(_C) >= 30:
            _C.pop(next(iter(_C)))
        _C[sym] = klines.load("um", sym)[
            ["ts", "open", "high", "low", "close", "quote_volume"]]
    return _C[sym]


def run(ev: pd.DataFrame, delay: int, barrier: float, days: int) -> pd.DataFrame:
    """One row per event: confirmation features + outcome from delayed entry."""
    H = days * 1440
    rows = []
    for sym, grp in ev.groupby("symbol"):
        d = kl(sym)
        TS = d["ts"].to_numpy(); O = d["open"].to_numpy()
        HI = d["high"].to_numpy(); LO = d["low"].to_numpy()
        CL = d["close"].to_numpy(); QV = d["quote_volume"].to_numpy()
        n = len(d)
        for ix, ts0 in zip(grp.index, grp["ts"].to_numpy()):
            i = int(np.searchsorted(TS, ts0))
            e0 = i + 1                      # immediate-entry bar
            e = e0 + delay                  # entry after watching `delay` bars
            if e + H >= n or e0 >= n:
                continue
            spike_close = CL[i]
            spike_qv = QV[i]
            entry = O[e]
            if not np.isfinite(entry) or entry <= 0 or spike_close <= 0:
                continue

            if delay > 0:
                w_hi = HI[e0:e]; w_lo = LO[e0:e]; w_cl = CL[e0:e]
                w_qv = QV[e0:e]
                if len(w_cl) == 0:
                    continue
                rng = w_hi.max() - w_lo.min()
                conf = {
                    "conf_ret": w_cl[-1] / spike_close - 1.0,
                    "conf_hold": float(w_lo.min() >= spike_close * 0.98),
                    "conf_vol_ratio": float(w_qv.sum() / max(spike_qv, 1e-9)),
                    "conf_maxup": w_hi.max() / spike_close - 1.0,
                    "conf_maxdn": w_lo.min() / spike_close - 1.0,
                    "conf_close_pos": (float((w_cl[-1] - w_lo.min()) / rng)
                                       if rng > 0 else 0.5),
                }
            else:
                conf = {k: np.nan for k in
                        ("conf_ret", "conf_hold", "conf_vol_ratio",
                         "conf_maxup", "conf_maxdn", "conf_close_pos")}

            hi = HI[e:e + H]; lo = LO[e:e + H]
            up, dn = entry * (1 + barrier), entry * (1 - barrier)
            iu = np.argmax(hi >= up) if (hi >= up).any() else 10 ** 9
            il = np.argmax(lo <= dn) if (lo <= dn).any() else 10 ** 9
            rows.append({
                "symbol": sym, "day": ev.at[ix, "day"], "ts": int(ts0),
                "entry_slip": entry / O[e0] - 1.0,     # cost of having waited
                "Y": 1.0 if iu < il else 0.0,
                **conf,
            })
    return pd.DataFrame(rows)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--barrier", type=float, default=0.30)
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--sample", type=int, default=12000)
    ap.add_argument("--delays", default="0,15,30,60,120,240")
    args = ap.parse_args()

    src = DATA_DIR / "ml_dataset_depth_all.parquet"
    ev = pd.read_parquet(src)[["symbol", "day", "ts"]]
    if len(ev) > args.sample:
        ev = ev.sample(args.sample, random_state=1)
    ev = ev.sort_values("ts").reset_index(drop=True)
    print(f"{len(ev):,} spike-days | +/-{args.barrier:.0%} / {args.days}d\n")

    delays = [int(x) for x in args.delays.split(",")]
    summary = []
    for dly in delays:
        r = run(ev, dly, args.barrier, args.days)
        if r.empty:
            continue
        base = r["Y"].mean() * 100
        slip = r["entry_slip"].mean() * 100
        row = {"delay_min": dly, "n": len(r), "base%": base,
               "avg_entry_slip%": slip}

        if dly > 0:
            mid = r["day"].quantile(0.5)
            h1, h2 = r["day"] < mid, r["day"] >= mid
            b1, b2 = r.loc[h1, "Y"].mean() * 100, r.loc[h2, "Y"].mean() * 100
            best = None
            for f in ("conf_ret", "conf_maxup", "conf_maxdn", "conf_close_pos",
                      "conf_vol_ratio", "conf_hold"):
                q = r[f].rank(pct=True)
                for lo, hi, lab in ((0.0, 0.20, "bot20"), (0.80, 1.0, "top20"),
                                    (0.90, 1.0, "top10")):
                    m = (q >= lo) & (q < hi if hi < 1.0 else q <= 1.0)
                    m = m.fillna(False)
                    if m.sum() < 150:
                        continue
                    s = r.loc[m, "Y"].mean() * 100
                    e1 = r.loc[m & h1, "Y"].mean() * 100 - b1
                    e2 = r.loc[m & h2, "Y"].mean() * 100 - b2
                    if not (np.isfinite(e1) and np.isfinite(e2)
                            and e1 > 0 and e2 > 0):
                        continue
                    if best is None or s > best[1]:
                        best = (f"{f} {lab}", s, int(m.sum()))
            if best:
                row["best_conf_cond"] = best[0]
                row["best%"] = best[1]
                row["best_n"] = best[2]
        summary.append(row)
        tail = ""
        if dly and "best%" in row:
            tail = f"  best[{row['best_conf_cond']}] {row['best%']:.2f}%"
        print(f"  delay {dly:>4}m  base {base:5.2f}%  slip {slip:+5.2f}%{tail}",
              flush=True)

    s = pd.DataFrame(summary)
    s.to_csv(OUT_DIR / "delayed_entry.csv", index=False)
    print("\n" + s.to_string(index=False, float_format=lambda v: f"{v:,.2f}"))
    d0 = s.loc[s.delay_min == 0, "base%"].iloc[0]
    if "best%" in s:
        b = s["best%"].max()
        n = int(s.loc[s["best%"].idxmax(), "best_n"])
        se = (b / 100 * (1 - b / 100) / max(n, 1)) ** 0.5 * 100
        print(f"\nimmediate entry, NO selection      : {d0:.2f}%")
        print(f"best delayed + confirmation        : {b:.2f}% "
              f"(n={n}, +/-{1.96*se:.2f}pp at 95%)")
        # The comparison that matters is against the best IMMEDIATE selection,
        # not against no selection at all — otherwise waiting gets credit for
        # the selection it is bundled with.
        print(f"best IMMEDIATE selection (sweep)   : 16.92%")
        if b - 1.96 * se > 16.92:
            print("waiting beats immediate selection")
        else:
            print("waiting does NOT beat immediate selection "
                  "(difference inside the confidence interval)")
    print(f"\n-> {OUT_DIR / 'delayed_entry.csv'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
