#!/usr/bin/env python3
"""
Does the path after entry carry usable information, and can a light model
turn it into money that a fixed bracket leaves on the table?

    python research/exit_path/monitor_eval.py

Reads out/monitor_rows.parquet (monitor_dataset.py). Two parts.

A. INFORMATION. At each checkpoint t, among positions still open under +10/-5,
   walk-forward GBMs (train months < M, test M; M = Aug, Sep, Oct) predict the
   forward race outcome from (i) the spike's entry features only, (ii) entry +
   path, (iii) path only. The AUC increment (ii)-(i) is what the path is worth.
   The same for "reaches +20% after t" -- is the tail visible from inside?

B. POLICY. An early-exit monitor: at each checkpoint, if P(win from here) < theta
   the position is closed at that minute's close; otherwise it rides to the
   bracket. theta is chosen on month M-1 (model trained on months < M-1), then
   the model is retrained on months < M and applied to M -- no number is tuned
   on the month it is judged on. Judged against the plain bracket on EV per
   trade, win rate, what it keeps of the bracket's winners (tail capture) and
   what it saves on the bracket's losers, with a day-level bootstrap.
   Two variants: A exits on low P alone; B exits only when also under water
   (never sells a winner early). A hand rule (time stop) is included so the
   model's contribution is separable from mere timing.

C. INSIGHT. Forward win rate at t=30 and t=60 by where the position sits --
   the kind of fact a trader can use whether or not a model ever ships.
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import warnings
import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import roc_auc_score

from predict5 import FEATS

warnings.filterwarnings("ignore")
ROOT = _pl.Path(__file__).resolve().parents[2]
GATE = _pl.Path(__file__).resolve().parents[2] / "data/clm_gate"   # was ../clm/spikes/data_gate
DAY = 86_400_000
T = (5, 15, 30, 60, 120, 240, 480)
FOLDS = ("2026-08", "2026-09", "2026-10")
# p_r5 / p_r15 are the path's 5- and 15-minute returns; the dataset names them
# r5 / r15, which collide with the spike's own r5 (5m volume ratio) in FEATS
PATH = ["ret_now", "max_sf", "min_sf", "dd_peak", "min_since_peak", "p_r5", "p_r15",
        "above_share", "rng_sf", "vol_vs_spike", "vol_vs_first5", "up_share15"]
ENTRY = FEATS + ["bench"]
GBM = dict(max_depth=3, max_iter=300, learning_rate=0.04, min_samples_leaf=40,
           l2_regularization=1.0, random_state=0)
THETAS = (0.04, 0.06, 0.08, 0.10, 0.12, 0.15, 0.20)


def prev_month(m: str) -> str:
    return (pd.Timestamp(m + "-01") - pd.offsets.MonthBegin(1)).strftime("%Y-%m")


def fit_predict(tr: pd.DataFrame, te: pd.DataFrame, cols: list[str], y: str) -> np.ndarray:
    if tr[y].nunique() < 2 or len(te) == 0:
        return np.full(len(te), np.nan)
    m = HistGradientBoostingClassifier(**GBM).fit(tr[cols].astype(float), tr[y].astype(int))
    return m.predict_proba(te[cols].astype(float))[:, 1]


def auc(y, p) -> float:
    y = np.asarray(y, int); p = np.asarray(p, float); ok = np.isfinite(p)
    return roc_auc_score(y[ok], p[ok]) if ok.sum() > 10 and 0 < y[ok].mean() < 1 else float("nan")


def simulate(S: pd.DataFrame, P: pd.DataFrame, theta: float, variant: str) -> pd.DataFrame:
    """Realized return per spike under the monitor. S: one row per spike (ev = bracket
    payoff). P: checkpoint rows with column p (P(win from here)). variant A: exit when
    p < theta; B: exit when p < theta AND ret_now < 0; TIME: exit at t=240 if ret_now<0."""
    real = S.set_index("id").ev.to_dict(); when = {i: None for i in real}
    for sid, g in P.sort_values("t").groupby("id", sort=False):
        for r in g.itertuples(index=False):
            if variant == "TIME":
                hit = r.t == 240 and r.ret_now < 0
            else:
                hit = np.isfinite(r.p) and r.p < theta and (variant == "A" or r.ret_now < 0)
            if hit:
                real[sid] = float(r.ret_now); when[sid] = int(r.t); break
    out = S[["id", "ts", "ev", "win", "res", "end_ret_sp"]].copy()
    out["real"] = out.id.map(real); out["exit_t"] = out.id.map(when)
    return out


def boot(parts: list[pd.DataFrame], n: int = 2000) -> tuple[float, float, float]:
    rng = np.random.default_rng(0); diffs = []
    folds = [(g, g.day.unique()) for g in parts]
    for _ in range(n):
        # resample DAYS with replacement inside each fold; a day drawn twice counts twice
        d = []
        for g, days in folds:
            pick = rng.choice(days, len(days), replace=True)
            d.append(pd.concat([g[g.day == x] for x in pick]))
        s = pd.concat(d)
        diffs.append((s.real - s.ev).mean())
    a = np.array(diffs); return float(a.mean()), float(np.percentile(a, 2.5)), float(np.percentile(a, 97.5))


def main() -> int:
    R = pd.read_parquet(ROOT / "out" / "monitor_rows.parquet").rename(columns={"r5": "p_r5", "r15": "p_r15"})
    N = pd.read_parquet(GATE / "numeric.parquet")[["id"] + FEATS]      # bench already rides on R
    S = R[R.t == 0].rename(columns={"end_ret": "end_ret_sp"})[["id", "ts", "month", "ev", "win", "res", "end_ret_sp", "peak"]]
    P = R[(R.t > 0) & R.open10].merge(N, on="id", how="left")
    P["y"] = (P.fwd_res10 == "win").astype(int); P["y20"] = P.fwd_max20.astype(int)
    print(f"{len(S):,} spikes, {len(P):,} open checkpoints under +10/-5\n")

    # ---------------- A. information ----------------
    print("=== A. AUC of the forward +10/-5 race from minute t (walk-forward, pooled Aug-Oct test rows) ===")
    print(f"  {'t':>4}{'n test':>8}{'fwd win%':>10} | {'entry':>7}{'entry+path':>12}{'path only':>11}{'  increment':>12} | {'+20% later: entry':>18}{'entry+path':>12}")
    for tt in T:
        g = P[P.t == tt]; pe, pp, po, pe20, pp20, ys, y20s = [], [], [], [], [], [], []
        for M in FOLDS:
            tr, te = g[g.month < M], g[g.month == M]
            if len(te) < 20 or len(tr) < 200:
                continue
            pe.append(fit_predict(tr, te, ENTRY, "y")); pp.append(fit_predict(tr, te, ENTRY + PATH, "y"))
            po.append(fit_predict(tr, te, PATH, "y")); ys.append(te.y.to_numpy())
            pe20.append(fit_predict(tr, te, ENTRY, "y20")); pp20.append(fit_predict(tr, te, ENTRY + PATH, "y20")); y20s.append(te.y20.to_numpy())
        if not ys:
            continue
        y = np.concatenate(ys); y20 = np.concatenate(y20s)
        a_e, a_p, a_o = auc(y, np.concatenate(pe)), auc(y, np.concatenate(pp)), auc(y, np.concatenate(po))
        print(f"  {tt:>4}{len(y):>8}{y.mean()*100:>9.1f}% | {a_e:>7.3f}{a_p:>12.3f}{a_o:>11.3f}{a_p-a_e:>+12.3f} | "
              f"{auc(y20, np.concatenate(pe20)):>18.3f}{auc(y20, np.concatenate(pp20)):>12.3f}")

    # ---------------- B. policy ----------------
    print("\n=== B. early-exit monitor vs the plain +10/-5 bracket (theta chosen on month M-1, judged on M) ===")
    results = {v: [] for v in ("A", "B", "TIME")}; chosen = {}
    for M in FOLDS:
        Msel = prev_month(M)
        S_M = S[S.month == M]; S_sel = S[S.month == Msel]
        # selection month: model trained strictly before it
        Psel = P[P.month == Msel].copy(); Psel["p"] = np.nan
        PM = P[P.month == M].copy(); PM["p"] = np.nan
        for tt in T:
            tr_sel = P[(P.t == tt) & (P.month < Msel)]; te_sel = Psel[Psel.t == tt]
            if len(tr_sel) >= 200 and len(te_sel):
                Psel.loc[te_sel.index, "p"] = fit_predict(tr_sel, te_sel, ENTRY + PATH, "y")
            tr_m = P[(P.t == tt) & (P.month < M)]; te_m = PM[PM.t == tt]
            if len(tr_m) >= 200 and len(te_m):
                PM.loc[te_m.index, "p"] = fit_predict(tr_m, te_m, ENTRY + PATH, "y")
        for v in ("A", "B"):
            best = max(THETAS, key=lambda th: simulate(S_sel, Psel, th, v).real.mean())
            chosen[(M, v)] = best
            out = simulate(S_M, PM, best, v); out["fold"] = M; out["day"] = out.ts // DAY
            results[v].append(out)
        out = simulate(S_M, PM, 0, "TIME"); out["fold"] = M; out["day"] = out.ts // DAY
        results["TIME"].append(out)

    def summarize(name, parts):
        X = pd.concat(parts); brk = X.ev; mon = X.real
        winners = X[X.ev >= 0.10]; losers = X[X.res == "stop"]; top = X[X.end_ret_sp >= X.end_ret_sp.quantile(0.95)]
        ex = X.exit_t.notna()
        m, lo, hi = boot(parts)
        v = "BEATS bracket" if lo > 0 else "loses to bracket" if hi < 0 else "cannot tell apart"
        print(f"  {name:<6} EV/trade {mon.mean()*100:+.2f}% vs bracket {brk.mean()*100:+.2f}%  "
              f"({m*100:+.2f}pp [{lo*100:+.2f}, {hi*100:+.2f}]  {v})")
        print(f"         win rate {(mon>0).mean()*100:.1f}% vs {(brk>0).mean()*100:.1f}% | exits {ex.sum()}/{len(X)} "
              f"({ex.mean()*100:.0f}%), median exit minute {X.exit_t.median() if ex.any() else float('nan'):.0f}")
        print(f"         kept of bracket WINNERS' payoff: {mon[winners.index].sum()/max(brk[winners.index].sum(),1e-9)*100:.0f}%  "
              f"| top-5% end-return spikes: {mon[top.index].mean()*100:+.2f}% vs {brk[top.index].mean()*100:+.2f}%  "
              f"| on bracket STOPS: {mon[losers.index].mean()*100:+.2f}% vs {brk[losers.index].mean()*100:+.2f}%")
    for v, label in (("A", "A: exit if P<theta"), ("B", "B: exit if P<theta and under water"), ("TIME", "time stop @240m if under water")):
        print(f"\n  [{label}]  theta by fold: {[chosen.get((M, v)) for M in FOLDS] if v != 'TIME' else '-'}")
        summarize(v, results[v])

    # ---------------- C. insight ----------------
    print("\n=== C. where open positions stand vs what happens next (+10/-5 race from t; all months) ===")
    for tt in (30, 60):
        g = P[P.t == tt]
        print(f"  t = {tt} min, {len(g):,} open positions, forward win {g.y.mean()*100:.1f}%  stop {(g.fwd_res10=='stop').mean()*100:.1f}%")
        for col, bins, lab in (("ret_now", [-.05, -.03, -.015, 0, .015, .03, .10], "P&L now"),
                               ("dd_peak", [-.2, -.04, -.02, -.01, 0.0001], "drawdown from peak"),
                               ("vol_vs_spike", [0, .02, .05, .1, 10], "volume now / spike bar")):
            b = pd.cut(g[col], bins); t = g.groupby(b, observed=True).agg(n=("y", "size"), win=("y", "mean"),
                                                                           stop=("fwd_res10", lambda s: (s == "stop").mean()),
                                                                           big=("y20", "mean"))
            print(f"    by {lab}: " + "  ".join(f"{i}: win {w*100:.0f}% stop {s*100:.0f}% +20%:{bg*100:.0f}% (n={n})"
                                                 for i, (n, w, s, bg) in t.iterrows()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
