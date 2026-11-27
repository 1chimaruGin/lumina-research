#!/usr/bin/env python3
"""
End-to-end money simulation on the v2 selector.

    python final_sim.py

Runs the configuration that testing actually selected, rather than the one that
looks best in a grid:

    selector   pipeline v2, set C (spike + pool + spot features)
    entry      only after a +2% confirmation move; unconfirmed signals are
               not traded, and are counted as no-trades rather than dropped
    leverage   5x — 10x liquidates 59% of signals and throws away winners
    exit       take profit +50%, or liquidation, or 7-day time exit
    size       fixed fraction of the running balance

Swept over confidence gates so the trade-off between how often it speaks and how
often it is right is visible in money rather than in accuracy alone. A gate that
raises accuracy while cutting the number of trades can easily end up poorer.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from vss import klines                                        # noqa: E402
from vss.config import OUT_DIR                                # noqa: E402

_C: dict[str, pd.DataFrame] = {}


def kl(sym):
    if sym not in _C:
        if len(_C) >= 20:
            _C.pop(next(iter(_C)))
        _C[sym] = klines.load("um", sym)[["ts", "open", "high", "low", "close"]]
    return _C[sym]


def simulate(sel, lev, tp, confirm, days, fee_bps, slip_bps):
    liq = 1.0 / lev - 0.01
    H = days * 1440
    out = []
    for sym, grp in sel.groupby("symbol"):
        d = kl(sym)
        O = d["open"].to_numpy(); HI = d["high"].to_numpy()
        LO = d["low"].to_numpy(); CL = d["close"].to_numpy()
        n = len(d)
        for k, e in zip(grp.index, grp["entry_i"].to_numpy()):
            e = int(e)
            if e + H >= n:
                continue
            sig = O[e]
            hi = HI[e:e + H]; lo = LO[e:e + H]; cl = CL[e:e + H]
            trig = sig * (1 + confirm)
            if confirm > 0:
                if not (hi >= trig).any():
                    out.append({"i": k, "traded": 0, "r": 0.0, "res": "NO-CONFIRM"})
                    continue
                j = int(np.argmax(hi >= trig)); en = trig
            else:
                j, en = 0, sig
            h2, l2, c2 = hi[j:], lo[j:], cl[j:]
            iu = np.argmax(h2 >= en*(1+tp)) if (h2 >= en*(1+tp)).any() else 10**9
            il = np.argmax(l2 <= en*(1-liq)) if (l2 <= en*(1-liq)).any() else 10**9
            if il <= iu and il < 10**9:
                r, res = -liq, "LIQ"
            elif iu < 10**9:
                r, res = tp, "TP"
            else:
                r, res = c2[-1]/en - 1.0, "TIME"
            out.append({"i": k, "traded": 1, "r": r, "res": res})
    return pd.DataFrame(out).set_index("i")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--capital", type=float, default=100.0)
    ap.add_argument("--lev", type=float, default=5.0)
    ap.add_argument("--tp", type=float, default=0.50)
    ap.add_argument("--confirm", type=float, default=0.02)
    ap.add_argument("--frac", type=float, default=0.10)
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--fee-bps", type=float, default=4.5)
    ap.add_argument("--slip-bps", type=float, default=25.0)
    ap.add_argument("--set", default="C")
    a = ap.parse_args()

    S = pd.read_parquet(OUT_DIR / f"pipev2_{a.set}.parquet")
    S = S.sort_values("entry_ts").reset_index(drop=True)
    cost = 2 * (a.fee_bps + a.slip_bps) / 10_000.0
    print(f"selector: pipeline v2 set {a.set} | {len(S):,} scored candidates")
    print(f"config: {a.lev:g}x, +{a.confirm:.0%} confirmation, TP +{a.tp:.0%}, "
          f"{a.frac:.0%} per signal, liq {-(1/a.lev-0.01):.0%}\n")

    print(f"{'gate':<7}{'signals':>8}{'traded':>8}{'coins':>7}{'TP%':>7}"
          f"{'LIQ%':>7}{'acc%':>7}{'final $':>11}{'maxDD':>7}{'streak':>7}")
    rows = []
    for gate in (0.20, 0.30, 0.40, 0.50, 0.60):
        sel = S[S["_p"] >= gate].copy()
        if len(sel) < 15:
            continue
        R = simulate(sel, a.lev, a.tp, a.confirm, a.days,
                     a.fee_bps, a.slip_bps)
        X = sel.join(R).dropna(subset=["traded"])
        tr = X[X.traded == 1]
        if len(tr) < 10:
            continue
        bal = peak = a.capital
        mdd = 0.0; run = mx = 0
        for _, r in X.sort_values("entry_ts").iterrows():
            if not r["traded"]:
                continue
            stake = bal * a.frac
            pnl = max(stake * a.lev * (r["r"] - cost), -stake)
            bal += pnl
            peak = max(peak, bal); mdd = max(mdd, 1 - bal/peak)
            run = run + 1 if pnl < 0 else 0
            mx = max(mx, run)
        vc = tr["res"].value_counts(normalize=True) * 100
        print(f"p{gate:<6.2f}{len(X):>8}{len(tr):>8}{tr['symbol'].nunique():>7}"
              f"{vc.get('TP',0):>6.1f}%{vc.get('LIQ',0):>6.1f}%"
              f"{X['Y'].mean()*100:>6.1f}%{bal:>11,.0f}{mdd:>6.0%}{mx:>7}")
        rows.append({"gate": gate, "signals": len(X), "trades": len(tr),
                     "coins": tr["symbol"].nunique(), "acc": X["Y"].mean()*100,
                     "final": bal, "mdd": mdd, "streak": mx})
    R = pd.DataFrame(rows)
    R.to_csv(OUT_DIR / "final_sim.csv", index=False)
    if not R.empty:
        b = R.sort_values("final", ascending=False).iloc[0]
        print(f"\nbest gate p{b['gate']:.2f}: ${a.capital:g} -> ${b['final']:,.0f} "
              f"on {int(b['trades'])} trades across {int(b['coins'])} coins")
        print(f"  max drawdown {b['mdd']:.0%}, worst losing streak "
              f"{int(b['streak'])}")
    print(f"-> {OUT_DIR / 'final_sim.csv'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
