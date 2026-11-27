#!/usr/bin/env python3
"""
Monitor policy v2: exit on EXPECTED PAYOFF, not on P(win).

    python research/exit_path/monitor_policy2.py

monitor_eval.py showed the path after entry carries real information (AUC
increment +0.02 at 5 min rising to +0.21 at 8 h) and that an early-exit rule
on P(win) < theta converts none of it: it dumped 70% of positions at minute 5
and kept half the winners' payoff. P(win) was the wrong decision variable --
a position at -3% with 3% win odds should still be HELD if its expected
forward payoff beats -3%, and one at +1% with 12% win odds may be worth
closing. The decision is E[payoff if held] vs the P&L realised by exiting now.

So: a GBM REGRESSOR on the forward bracket payoff from t (+10% / -5% / close
at the window end), and the rule  exit  iff  predicted payoff < ret_now - margin.
margin chosen on month M-1, judged on M. Also reported: hours of capital each
policy ties up per trade, because a wash on EV per trade that frees capital is
a gain on EV per day.
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))

import warnings
import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor

from monitor_eval import DAY, ENTRY, FOLDS, GATE, GBM, PATH, ROOT, T, boot, prev_month
from predict5 import FEATS

warnings.filterwarnings("ignore")
MARGINS = (-0.01, -0.005, 0.0, 0.005, 0.01, 0.02)
FEE = 0.0008            # round trip, taker, rough -- applied to a monitor exit only
# v3: no decision before this minute. v1/v2 both made most exits at minute 5, where
# the path's AUC increment is +0.02; at 240 it is +0.14 and at 480 +0.21.
import os as _os
MIN_T = int(_os.environ.get("MIN_T", "0"))


def fwd_pay(df: pd.DataFrame) -> np.ndarray:
    return np.select([df.fwd_res10 == "win", df.fwd_res10 == "stop"], [0.10, -0.05], df.end_ret)


def fit_pred(tr, te):
    if len(tr) < 200 or len(te) == 0:
        return np.full(len(te), np.nan)
    m = HistGradientBoostingRegressor(**GBM).fit(tr[ENTRY + PATH].astype(float), tr.pay)
    return m.predict(te[ENTRY + PATH].astype(float))


def simulate(S, P, margin, under_only, time_rule=False):
    real = S.set_index("id").ev.to_dict(); when = {}
    for sid, g in P.sort_values("t").groupby("id", sort=False):
        for r in g.itertuples(index=False):
            if r.t < MIN_T:
                continue
            if time_rule:
                hit = r.t == 240 and r.ret_now < 0
            else:
                hit = np.isfinite(r.pred) and r.pred < r.ret_now - margin and (not under_only or r.ret_now < 0)
            if hit:
                real[sid] = float(r.ret_now) - FEE; when[sid] = int(r.t); break
    out = S[["id", "ts", "ev", "win", "res", "end_ret_sp", "hold_min"]].copy()
    out["real"] = out.id.map(real); out["exit_t"] = out.id.map(when)
    out["hold"] = out.exit_t.fillna(out.hold_min)
    return out


def main() -> int:
    R = pd.read_parquet(ROOT / "out" / "monitor_rows.parquet").rename(columns={"r5": "p_r5", "r15": "p_r15"})
    N = pd.read_parquet(GATE / "numeric.parquet")[["id"] + FEATS]
    S = R[R.t == 0].rename(columns={"end_ret": "end_ret_sp"}).copy()
    S["hold_min"] = np.fmin(S.fu10.fillna(1441), S.fd10.fillna(1441))   # bracket's own holding time
    S = S[["id", "ts", "month", "ev", "win", "res", "end_ret_sp", "hold_min"]]
    P = R[(R.t > 0) & R.open10].merge(N, on="id", how="left"); P["pay"] = fwd_pay(P)

    results = {k: [] for k in ("all", "under")}; chosen = {}
    for M in FOLDS:
        Msel = prev_month(M)
        Psel = P[P.month == Msel].copy(); PM = P[P.month == M].copy(); Psel["pred"] = np.nan; PM["pred"] = np.nan
        for tt in T:
            a = Psel.index[Psel.t == tt]; b = PM.index[PM.t == tt]
            Psel.loc[a, "pred"] = fit_pred(P[(P.t == tt) & (P.month < Msel)], Psel.loc[a])
            PM.loc[b, "pred"] = fit_pred(P[(P.t == tt) & (P.month < M)], PM.loc[b])
        for key, under in (("all", False), ("under", True)):
            best = max(MARGINS, key=lambda mg: simulate(S[S.month == Msel], Psel, mg, under).real.mean())
            chosen[(M, key)] = best
            out = simulate(S[S.month == M], PM, best, under); out["fold"] = M; out["day"] = out.ts // DAY
            results[key].append(out)

    # the hand rule, with the same capital accounting, so the model's contribution is separable
    results["time"] = []
    for M in FOLDS:
        out = simulate(S[S.month == M], P[P.month == M].assign(pred=np.nan), 0.0, True, time_rule=True)
        out["fold"] = M; out["day"] = out.ts // DAY; results["time"].append(out)

    print(f"=== monitor v2: exit iff E[payoff if held] < P&L now - margin  (vs plain +10/-5 bracket)   MIN_T={MIN_T} ===")
    for key, label in (("all", "any position"), ("under", "only when under water"), ("time", "TIME STOP @240m if under water (no model)")):
        X = pd.concat(results[key]); brk, mon = X.ev, X.real
        m, lo, hi = boot(results[key])
        v = "BEATS bracket" if lo > 0 else "loses to bracket" if hi < 0 else "cannot tell apart"
        winners = X.ev >= 0.10; stops = X.res == "stop"; top = X.end_ret_sp >= X.end_ret_sp.quantile(.95)
        ex = X.exit_t.notna()
        print(f"\n  [{label}]  margin by fold {[chosen.get((M, key), '-') for M in FOLDS]}")
        print(f"  EV/trade {mon.mean()*100:+.2f}% vs {brk.mean()*100:+.2f}%   ({m*100:+.2f}pp [{lo*100:+.2f}, {hi*100:+.2f}]  {v})")
        print(f"  win rate {(mon>0).mean()*100:.1f}% vs {(brk>0).mean()*100:.1f}%  | exits {ex.sum()}/{len(X)} ({ex.mean()*100:.0f}%), "
              f"median exit minute {X.exit_t.median() if ex.any() else float('nan'):.0f}")
        print(f"  kept of winners' payoff {mon[winners].sum()/brk[winners].sum()*100:.0f}%  | top-5% spikes {mon[top].mean()*100:+.2f}% vs {brk[top].mean()*100:+.2f}%"
              f"  | on bracket stops {mon[stops].mean()*100:+.2f}% vs {brk[stops].mean()*100:+.2f}%")
        hb, hm = X.hold_min.mean()/60, X.hold.mean()/60
        print(f"  capital: mean hold {hm:.1f}h vs {hb:.1f}h  ->  EV per hour of capital {mon.mean()/hm*100:+.3f}% vs {brk.mean()/hb*100:+.3f}%")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
