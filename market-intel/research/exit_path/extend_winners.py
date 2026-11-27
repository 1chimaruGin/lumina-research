#!/usr/bin/env python3
"""
Extend winners conditionally: at the minute +10% is first touched, hold with a
trailing stop when the path says +20% is coming; otherwise take the +10%.

    python research/exit_path/extend_winners.py

Every exit policy lost by selling the tail (§4.6 of RESEARCH.md). This acts
only on bracket WINNERS, at the moment the bracket would take profit, so it
cannot sell a loser early -- the only risk is giving back part of a win.

Per bracket winner (same entry / window / tie rules as bracket_eval.race):
  touch state     path features over bars [0..k] where k is the first bar whose
                  high >= +10%, plus the spike's entry features
  extended run    from bar k+1: trailing stop at (running peak - 5%), peak
                  seeded with the high so far; a bar whose low breaches the
                  trail exits at the trail price (the breach is assumed to
                  come before any new high in that bar); variant CAP takes
                  +20% if the high reaches it first; variant RIDE has no cap
  label           y20 = the CAP run ends at +20% (not trail, not window end)

Policy: extend iff P(y20 | touch state) > phi, phi chosen on month M-1 with a
model trained before M-1; retrained on months < M and judged on M. Arms:
bracket (take +10%), extend-ALL (the unconditional ladder that already failed,
for attribution), conditional CAP, conditional RIDE. EV is over ALL spikes in
the month (non-winners keep their bracket payoff), day-bootstrapped.
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))

import warnings
import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import roc_auc_score

from live.common import AFTER, MIN
from monitor_eval import DAY, FOLDS, GATE, GBM, ROOT, prev_month
from predict5 import FEATS
from vss import klines

warnings.filterwarnings("ignore")
TARGET, STOP, EXT, TRAIL = 0.10, -0.05, 0.20, 0.05
PHIS = (0.25, 0.35, 0.45, 0.55, 0.65)
ENTRY = FEATS + ["bench"]
TOUCH = ["k_min", "close_touch", "over_touch", "min_sf", "dd_close", "p_r5", "p_r15",
         "above_share", "vol_touch_vs_spike", "vol5_vs_spike", "up_share15", "bars_up_to_touch"]


def extended_run(hi, lo, cl, k, cap):
    """payoff and how it ended, holding from bar k+1 with a peak-5% trail."""
    peak = float(hi[:k + 1].max())
    for j in range(k + 1, len(hi)):
        trail = peak - TRAIL
        if lo[j] <= trail:
            return trail, "trail"
        if cap and hi[j] >= EXT:
            return EXT, "cap"
        peak = max(peak, float(hi[j]))
    return float(cl[-1]), "end"


def rows_for(sym, spikes):
    try:
        d = klines.load("um", sym)
    except Exception:                                           # noqa: BLE001
        return []
    if d is None or d.empty:
        return []
    t = d.ts.to_numpy(); H = d.high.to_numpy(float); L = d.low.to_numpy(float); C = d.close.to_numpy(float)
    V = (d.quote_volume if "quote_volume" in d else d.volume).to_numpy(float)
    out = []
    for r in spikes.itertuples(index=False):
        ts = int(r.ts); i = int(np.searchsorted(t, ts))
        if i >= len(t) or t[i] != ts:
            continue
        e = i + 1
        if e >= len(t) or t[e] != ts + MIN:
            continue
        en = (H[e] + L[e])/2
        if not np.isfinite(en) or en <= 0:
            continue
        m0 = e + 1
        j = min(m0 + AFTER, len(t), int(np.searchsorted(t, ts + 2*MIN + AFTER*MIN)))
        if j - m0 < AFTER - 40:
            continue
        hi = H[m0:j]/en - 1; lo = L[m0:j]/en - 1; cl = C[m0:j]/en - 1; vol = V[m0:j]
        up = np.flatnonzero(hi >= TARGET); dn = np.flatnonzero(lo <= STOP)
        if not len(up) or (len(dn) and dn[0] <= up[0]):
            continue                                            # not a bracket win
        k = int(up[0])
        pay_cap, end_cap = extended_run(hi, lo, cl, k, cap=True)
        pay_ride, end_ride = extended_run(hi, lo, cl, k, cap=False)
        sv = V[i]
        out.append({"id": r.id, "symbol": sym, "ts": ts,
                    "k_min": k + 1, "close_touch": float(cl[k]), "over_touch": float(hi[k] - TARGET),
                    "min_sf": float(lo[:k + 1].min()), "dd_close": float((1 + cl[k])/(1 + hi[:k + 1].max()) - 1),
                    "p_r5": float(cl[k] - (cl[k - 5] if k >= 5 else 0.0)), "p_r15": float(cl[k] - (cl[k - 15] if k >= 15 else 0.0)),
                    "above_share": float((cl[:k + 1] > 0).mean()),
                    "vol_touch_vs_spike": float(vol[k]/sv) if sv > 0 else np.nan,
                    "vol5_vs_spike": float(vol[max(0, k - 4):k + 1].mean()/sv) if sv > 0 else np.nan,
                    "up_share15": float((np.diff(cl[max(0, k - 15):k + 1]) > 0).mean()) if k >= 1 else 0.5,
                    "bars_up_to_touch": k + 1,
                    "pay_cap": pay_cap, "end_cap": end_cap, "pay_ride": pay_ride, "end_ride": end_ride,
                    "fwd_peak": float(hi[k + 1:].max()) if k + 1 < len(hi) else float(hi[k]),
                    "y20": int(end_cap == "cap")})
    return out


def fit_pred(tr, te, cols):
    if len(tr) < 100 or len(te) == 0 or tr.y20.nunique() < 2:
        return np.full(len(te), np.nan)
    m = HistGradientBoostingClassifier(**GBM).fit(tr[cols].astype(float), tr.y20)
    return m.predict_proba(te[cols].astype(float))[:, 1]


def month_ev(S_M, W_M, extend_mask, pay_col):
    """EV over all spikes in the month: non-winners keep bracket ev; winners take +10% unless extended."""
    real = S_M.set_index("id").ev.copy()
    w = W_M.set_index("id")
    ext = w.index[extend_mask]
    real.loc[ext] = w.loc[ext, pay_col]
    return real


def boot(parts, n=2000):
    rng = np.random.default_rng(0); out = []
    folds = [(g, g.day.unique()) for g in parts]
    for _ in range(n):
        s = pd.concat([pd.concat([g[g.day == x] for x in rng.choice(days, len(days), replace=True)]) for g, days in folds])
        out.append((s.real - s.ev).mean())
    a = np.array(out); return float(a.mean()), float(np.percentile(a, 2.5)), float(np.percentile(a, 97.5))


def main() -> int:
    meta = pd.read_parquet(GATE / "meta.parquet")
    N = pd.read_parquet(GATE / "numeric.parquet")[["id"] + ENTRY]
    wins = meta[meta.res == "win"]
    rows = []
    for sym, g in wins.groupby("symbol"):
        rows += rows_for(sym, g)
    W = pd.DataFrame(rows).merge(meta[["id", "month", "ev", "band", "bench"]].drop(columns=["bench"]), on="id").merge(N, on="id")
    W["day"] = W.ts // DAY
    print(f"{len(W):,} bracket winners with a touch state (of {len(wins):,})   "
          f"+20% reached before the trail: {W.y20.mean()*100:.1f}%   trail-outs {(W.end_cap=='trail').mean()*100:.1f}%   "
          f"window-end {(W.end_cap=='end').mean()*100:.1f}%")
    print(f"unconditional extension payoff, all winners: CAP {W.pay_cap.mean()*100:+.2f}%  RIDE {W.pay_ride.mean()*100:+.2f}%  "
          f"vs take-profit +10.00%   (RIDE p90 {W.pay_ride.quantile(.9)*100:+.1f}%, max {W.pay_ride.max()*100:+.0f}%)")

    print("\n=== insight: P(+20% before trail) at the touch, all winners ===")
    for col, bins, lab in (("k_min", [0, 15, 60, 240, 720, 1500], "minutes to touch"),
                           ("close_touch", [-1, .08, .10, .12, 1], "close of the touch bar"),
                           ("vol_touch_vs_spike", [0, .05, .2, .5, 100], "touch-bar volume / spike bar"),
                           ("min_sf", [-.06, -.03, -.015, 0.01], "worst drawdown before the touch")):
        b = pd.cut(W[col], bins); tt = W.groupby(b, observed=True).agg(n=("y20", "size"), p=("y20", "mean"), ride=("pay_ride", "mean"))
        print(f"  by {lab}: " + "  ".join(f"{i}: {p*100:.0f}% (ride {r*100:+.1f}%, n={n})" for i, (n, p, r) in tt.iterrows()))

    print("\n=== walk-forward: can the touch state see +20% coming? ===")
    cols_all = ENTRY + TOUCH
    aucs = {"entry": [], "touch": [], "entry+touch": []}; ys = []
    for M in FOLDS:
        tr, te = W[W.month < M], W[W.month == M]
        if len(te) < 15:
            continue
        for name, cols in (("entry", ENTRY), ("touch", TOUCH), ("entry+touch", cols_all)):
            aucs[name].append(fit_pred(tr, te, cols))
        ys.append(te.y20.to_numpy())
    y = np.concatenate(ys)
    print("  " + "   ".join(f"{k}: AUC {roc_auc_score(y, np.concatenate(v)):.3f}" for k, v in aucs.items()) + f"   (n={len(y)}, +20% rate {y.mean()*100:.0f}%)")

    print("\n=== policy, judged on all spikes of the month (phi chosen on M-1) ===")
    arms = {"extend ALL (CAP)": [], "extend ALL (RIDE)": [], "conditional CAP": [], "conditional RIDE": []}
    chosen = {}
    for M in FOLDS:
        Msel = prev_month(M)
        S_M = meta[meta.month == M]; S_sel = meta[meta.month == Msel]
        W_M = W[W.month == M].copy(); W_sel = W[W.month == Msel].copy()
        W_sel["p"] = fit_pred(W[W.month < Msel], W_sel, cols_all)
        W_M["p"] = fit_pred(W[W.month < M], W_M, cols_all)
        for key, pay in (("conditional CAP", "pay_cap"), ("conditional RIDE", "pay_ride")):
            best = max(PHIS, key=lambda ph: month_ev(S_sel, W_sel, (W_sel.p > ph).to_numpy(), pay).mean())
            chosen[(M, key)] = best
            real = month_ev(S_M, W_M, (W_M.p > best).to_numpy(), pay)
            arms[key].append(pd.DataFrame({"id": real.index, "real": real.values}).merge(S_M[["id", "ev", "ts"]], on="id").assign(day=lambda x: x.ts // DAY, fold=M,
                                                                                                                                extended=lambda x: x.id.isin(W_M.id[W_M.p > best])))
        for key, pay in (("extend ALL (CAP)", "pay_cap"), ("extend ALL (RIDE)", "pay_ride")):
            real = month_ev(S_M, W_M, np.ones(len(W_M), bool), pay)
            arms[key].append(pd.DataFrame({"id": real.index, "real": real.values}).merge(S_M[["id", "ev", "ts"]], on="id").assign(day=lambda x: x.ts // DAY, fold=M,
                                                                                                                                extended=lambda x: x.id.isin(W_M.id)))
    base = pd.concat(arms["extend ALL (CAP)"]).ev.mean()
    print(f"  bracket EV/trade {base*100:+.3f}%  over {sum(len(a) for a in arms['extend ALL (CAP)']):,} spikes, "
          f"{sum(int(a.extended.sum()) for a in arms['extend ALL (CAP)'])} winners")
    for key, parts in arms.items():
        X = pd.concat(parts); m, lo, hi = boot(parts)
        v = "BEATS bracket" if lo > 0 else "loses" if hi < 0 else "cannot tell apart"
        ext = X[X.extended]
        ph = f"  phi {[chosen.get((M, key), '-') for M in FOLDS]}" if key.startswith("conditional") else ""
        print(f"  {key:<18} EV/trade {X.real.mean()*100:+.3f}%  ({m*100:+.3f}pp [{lo*100:+.3f}, {hi*100:+.3f}]  {v})"
              f"  | extended {len(ext)} winners, their payoff {ext.real.mean()*100:+.2f}% vs +10.00%{ph}")
    W.to_parquet(ROOT / "out" / "extend_winners.parquet")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
