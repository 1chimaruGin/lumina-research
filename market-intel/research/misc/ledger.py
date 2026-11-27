#!/usr/bin/env python3
"""
Full money ledger for the best measured configuration.

    python ledger.py --capital 100

Reports what was actually put in, what was actually traded, what the costs came
to, and what came out — rather than a single headline multiple. The distinction
that matters most here is between CAPITAL (the $100 deposited once) and NOTIONAL
(the sum of every position's size at 5x), because fees and slippage are charged
on the second and people budget for the first.

Configuration is the best one found: 5x, entry only after a +2% confirmation
move, take profit +50%, stake 10% of the current balance per signal, and a
signal that never confirms is simply not traded.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from profit_eval import kl                                    # noqa: E402
from vss.config import OUT_DIR                                # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--capital", type=float, default=100.0)
    ap.add_argument("--lev", type=float, default=5.0)
    ap.add_argument("--frac", type=float, default=0.10)
    ap.add_argument("--tp", type=float, default=0.50)
    ap.add_argument("--confirm", type=float, default=0.02)
    ap.add_argument("--fee-bps", type=float, default=4.5)
    ap.add_argument("--slip-bps", type=float, default=25.0)
    ap.add_argument("--days", type=int, default=7)
    a = ap.parse_args()

    liq = 1.0 / a.lev - 0.01
    H = a.days * 1440
    S = pd.read_csv(OUT_DIR / "leverage_sim.csv").sort_values("entry_ts")
    S = S.reset_index(drop=True)

    rows = []
    for sym, grp in S.groupby("symbol"):
        d = kl(sym)
        O = d["open"].to_numpy(); HI = d["high"].to_numpy()
        LO = d["low"].to_numpy(); CL = d["close"].to_numpy()
        for k, e in zip(grp.index, grp["entry_i"].to_numpy()):
            e = int(e); sig_px = O[e]
            hi = HI[e:e + H]; lo = LO[e:e + H]; cl = CL[e:e + H]
            trig = sig_px * (1 + a.confirm)
            if not (hi >= trig).any():
                rows.append({"i": k, "symbol": sym, "dday": S.at[k, "dday"],
                             "traded": 0, "px_ret": 0.0, "result": "NO-CONFIRM"})
                continue
            j = int(np.argmax(hi >= trig))
            en = trig
            h2, l2, c2 = hi[j:], lo[j:], cl[j:]
            iu = (np.argmax(h2 >= en * (1 + a.tp))
                  if (h2 >= en * (1 + a.tp)).any() else 10 ** 9)
            il = (np.argmax(l2 <= en * (1 - liq))
                  if (l2 <= en * (1 - liq)).any() else 10 ** 9)
            if il <= iu and il < 10 ** 9:
                r, res = -liq, "LIQUIDATED"
            elif iu < 10 ** 9:
                r, res = a.tp, "TAKE PROFIT"
            else:
                r, res = c2[-1] / en - 1.0, "TIME EXIT"
            rows.append({"i": k, "symbol": sym, "dday": S.at[k, "dday"],
                         "traded": 1, "px_ret": r, "result": res})
    L = pd.DataFrame(rows).sort_values("i").reset_index(drop=True)

    cost_rate = 2 * (a.fee_bps + a.slip_bps) / 10_000.0
    bal = a.capital
    staked = notional = costs = 0.0
    peak, mdd = bal, 0.0
    eq = [bal]
    for _, r in L.iterrows():
        if not r["traded"]:
            eq.append(bal)
            continue
        stake = bal * a.frac
        nom = stake * a.lev
        c = nom * cost_rate
        pnl = nom * r["px_ret"] - c
        pnl = max(pnl, -stake)                    # cannot lose more than stake
        bal += pnl
        staked += stake; notional += nom; costs += c
        peak = max(peak, bal); mdd = max(mdd, 1 - bal / peak)
        eq.append(bal)
    L["_"] = 0

    n_tr = int(L["traded"].sum())
    span = (pd.to_datetime(L["dday"]).max() - pd.to_datetime(L["dday"]).min()).days
    print(f"CONFIG  {a.lev:g}x | +{a.confirm:.0%} confirmation entry | "
          f"TP +{a.tp:.0%} | {a.frac:.0%} of balance per signal")
    print(f"        liquidation at {-liq:.0%} | costs "
          f"{a.fee_bps:g}bp fee + {a.slip_bps:g}bp slippage per side\n")

    print("MONEY IN")
    print(f"  deposited (once)                    ${a.capital:>12,.2f}")
    print(f"  additional deposits                 ${0:>12,.2f}")
    print(f"  TOTAL INVESTED                      ${a.capital:>12,.2f}")

    print("\nACTIVITY")
    print(f"  signals produced                    {len(L):>13,}")
    print(f"  never confirmed (not traded)        "
          f"{len(L)-n_tr:>13,}  ({100*(len(L)-n_tr)/len(L):.0f}%)")
    print(f"  trades actually taken               {n_tr:>13,}")
    print(f"  distinct coins                      {L[L.traded==1]['symbol'].nunique():>13,}")
    print(f"  period covered                      {span:>13,} days")
    print(f"  cumulative stake (re-used capital)  ${staked:>12,.2f}")
    print(f"  cumulative notional traded          ${notional:>12,.2f}")
    print(f"  total fees + slippage paid          ${costs:>12,.2f}")

    print("\nOUTCOMES")
    for k, v in L[L.traded == 1]["result"].value_counts().items():
        print(f"  {k:<34}{v:>13,}  ({100*v/n_tr:.1f}%)")

    print("\nMONEY OUT")
    print(f"  final balance                       ${bal:>12,.2f}")
    print(f"  net profit                          ${bal-a.capital:>+12,.2f}")
    print(f"  return on total invested            {100*(bal/a.capital-1):>+12,.0f}%")
    print(f"  multiple                            {bal/a.capital:>12,.1f}x")
    print(f"  max drawdown along the way          {mdd:>12.0%}")
    lowest = min(eq)
    print(f"  lowest balance reached              ${lowest:>12,.2f}")

    print(f"\nPER-TRADE AVERAGES")
    tr = L[L.traded == 1]
    print(f"  average stake                       ${staked/n_tr:>12,.2f}")
    print(f"  average position size (notional)    ${notional/n_tr:>12,.2f}")
    print(f"  cost per trade                      ${costs/n_tr:>12,.2f}")
    print(f"  signals per month                   {len(L)/max(span/30.4,1):>12,.1f}")
    print(f"  trades per month                    {n_tr/max(span/30.4,1):>12,.1f}")
    L.to_csv(OUT_DIR / "ledger.csv", index=False)
    print(f"\n-> {OUT_DIR / 'ledger.csv'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
