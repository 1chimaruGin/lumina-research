#!/usr/bin/env python3
"""
Honest portfolio simulation: capital is finite and positions overlap.

    python portfolio_v2.py

An earlier version compounded every trade sequentially, as though each closed
before the next opened. With 7-day holds and several signals a day that is
roughly thirty simultaneous positions being treated as thirty consecutive ones,
and it produced a terminal balance of $1.8e16 — which is how you know a backtest
has stopped describing anything.

This one runs a real book:

  * a signal can only be taken if there is uncommitted cash
  * every position occupies its stake until its OWN exit time — take profit,
    liquidation, or the 7-day horizon, whichever comes first
  * one position per coin at a time, so the same name appearing on four
    consecutive decision days is one bet, not four
  * stake is a fixed fraction of TOTAL equity (cash plus open positions), so
    sizing does not silently inflate as unrealised profit accrues
  * signals arriving with no free cash are recorded as MISSED rather than
    quietly dropped, because a strategy that only works with infinite capital
    should say so

Equity is marked at exits only. That understates interim drawdown but never
overstates the result, which is the right direction for an error to run.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

from vss import klines                                        # noqa: E402
from vss.config import OUT_DIR                                # noqa: E402

_C: dict[str, pd.DataFrame] = {}


def kl(sym):
    if sym not in _C:
        if len(_C) >= 20:
            _C.pop(next(iter(_C)))
        _C[sym] = klines.load("um", sym)[["ts", "open", "high", "low", "close"]]
    return _C[sym]


def resolve(sel, lev, tp, confirm, days):
    """Per signal: entry time, exit time, and gross price return."""
    liq = 1.0 / lev - 0.01
    H = days * 1440
    rows = []
    for sym, grp in sel.groupby("symbol"):
        d = kl(sym)
        TS = d["ts"].to_numpy(); O = d["open"].to_numpy()
        HI = d["high"].to_numpy(); LO = d["low"].to_numpy(); CL = d["close"].to_numpy()
        n = len(d)
        for k, e in zip(grp.index, grp["entry_i"].to_numpy()):
            e = int(e)
            if e + H >= n:
                continue
            sig = O[e]
            hi = HI[e:e + H]; lo = LO[e:e + H]; cl = CL[e:e + H]
            if confirm > 0:
                trig = sig * (1 + confirm)
                if not (hi >= trig).any():
                    continue                       # never confirmed: no trade
                j = int(np.argmax(hi >= trig)); en = trig
            else:
                j, en = 0, sig
            h2, l2, c2 = hi[j:], lo[j:], cl[j:]
            iu = np.argmax(h2 >= en*(1+tp)) if (h2 >= en*(1+tp)).any() else 10**9
            il = np.argmax(l2 <= en*(1-liq)) if (l2 <= en*(1-liq)).any() else 10**9
            if il <= iu and il < 10**9:
                r, res, off = -liq, "LIQ", il
            elif iu < 10**9:
                r, res, off = tp, "TP", iu
            else:
                r, res, off = c2[-1]/en - 1.0, "TIME", len(c2) - 1
            rows.append({"symbol": sym,
                         "t_in": int(TS[min(e + j, n - 1)]),
                         "t_out": int(TS[min(e + j + off, n - 1)]),
                         "r": r, "res": res})
    return pd.DataFrame(rows).sort_values("t_in").reset_index(drop=True)


def run(ev, capital, lev, frac, cost, max_pos):
    cash = capital
    open_pos = []            # (t_out, stake, r, symbol)
    eq_hist = [(ev["t_in"].iloc[0], capital)] if len(ev) else []
    taken = missed = dup = 0
    peak = capital; mdd = 0.0
    streak = mx = 0
    for _, s in ev.iterrows():
        t = s["t_in"]
        # close everything that finished before now
        still = []
        for t_out, stake, r, sym in open_pos:
            if t_out <= t:
                pnl = max(stake * lev * (r - cost), -stake)
                cash += stake + pnl
                streak = streak + 1 if pnl < 0 else 0
                mx = max(mx, streak)
                eq = cash + sum(p[1] for p in still)
                peak = max(peak, eq); mdd = max(mdd, 1 - eq / peak)
                eq_hist.append((t_out, eq))
            else:
                still.append((t_out, stake, r, sym))
        open_pos = still
        if any(p[3] == s["symbol"] for p in open_pos):
            dup += 1
            continue
        if len(open_pos) >= max_pos:
            missed += 1
            continue
        equity = cash + sum(p[1] for p in open_pos)
        stake = min(equity * frac, cash)
        if stake <= equity * 0.005:
            missed += 1
            continue
        cash -= stake
        open_pos.append((s["t_out"], stake, s["r"], s["symbol"]))
        taken += 1
    for t_out, stake, r, sym in open_pos:
        cash += stake + max(stake * lev * (r - cost), -stake)
    return cash, taken, missed, dup, mdd, mx


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--capital", type=float, default=100.0)
    ap.add_argument("--lev", type=float, default=5.0)
    ap.add_argument("--tp", type=float, default=0.50)
    ap.add_argument("--confirm", type=float, default=0.02)
    ap.add_argument("--frac", type=float, default=0.20)
    ap.add_argument("--max-pos", type=int, default=5)
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--fee-bps", type=float, default=4.5)
    ap.add_argument("--slip-bps", type=float, default=25.0)
    ap.add_argument("--set", default="C")
    a = ap.parse_args()

    S = pd.read_parquet(OUT_DIR / f"pipev2_{a.set}.parquet")
    cost = 2 * (a.fee_bps + a.slip_bps) / 10_000.0
    print(f"selector v2 set {a.set} | {a.lev:g}x | +{a.confirm:.0%} confirm | "
          f"TP +{a.tp:.0%} | {a.frac:.0%}/trade | max {a.max_pos} open\n")
    print(f"{'gate':<7}{'signals':>8}{'taken':>7}{'skip:open':>10}{'skip:dup':>9}"
          f"{'coins':>7}{'TP%':>7}{'LIQ%':>7}{'final $':>12}{'maxDD':>7}{'yrs':>6}")
    rows = []
    for gate in (0.20, 0.30, 0.40, 0.50, 0.60):
        sel = S[S["_p"] >= gate]
        if len(sel) < 15:
            continue
        ev = resolve(sel, a.lev, a.tp, a.confirm, a.days)
        if len(ev) < 10:
            continue
        bal, taken, missed, dup, mdd, mx = run(
            ev, a.capital, a.lev, a.frac, cost, a.max_pos)
        yrs = (ev["t_out"].max() - ev["t_in"].min()) / 1000 / 86400 / 365.25
        vc = ev["res"].value_counts(normalize=True) * 100
        print(f"p{gate:<6.2f}{len(ev):>8}{taken:>7}{missed:>10}{dup:>9}"
              f"{ev['symbol'].nunique():>7}{vc.get('TP',0):>6.1f}%"
              f"{vc.get('LIQ',0):>6.1f}%{bal:>12,.0f}{mdd:>6.0%}{yrs:>6.1f}")
        rows.append({"gate": gate, "signals": len(ev), "taken": taken,
                     "missed_full": missed, "skipped_dup": dup,
                     "coins": ev["symbol"].nunique(), "final": bal,
                     "mdd": mdd, "streak": mx, "years": yrs})
    R = pd.DataFrame(rows)
    R.to_csv(OUT_DIR / "portfolio_v2.csv", index=False)
    if not R.empty:
        b = R.sort_values("final", ascending=False).iloc[0]
        cagr = (b["final"] / a.capital) ** (1 / max(b["years"], 0.1)) - 1
        print(f"\nbest gate p{b['gate']:.2f}: ${a.capital:g} -> ${b['final']:,.0f} "
              f"over {b['years']:.1f} years  (CAGR {cagr*100:,.0f}%)")
        print(f"  {int(b['taken'])} trades taken, {int(b['missed_full'])} missed "
              f"for lack of free capital, {int(b['skipped_dup'])} skipped as "
              f"duplicates of an open position")
        print(f"  max drawdown {b['mdd']:.0%}, worst losing streak "
              f"{int(b['streak'])}")
    print(f"-> {OUT_DIR / 'portfolio_v2.csv'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
