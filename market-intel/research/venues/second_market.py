#!/usr/bin/env python3
"""
Second-market validation of the agent (RESEARCH.md §6 item 1).

    python research/venues/second_market.py            # ~minutes; writes out/second_market.json

Everything so far -- TRAIL15 beating the bracket on the >=0.85 pool, agent v1
(cut at P(stop)>0.25 from 30 min) on top of it -- was found on Binance and
could be a Binance artefact. Bybit, OKX and Aster have their own 1-minute
stores for Jul 17 - Oct 17 2026 and their own 50x spikes (backfill_spikes.py
--venue). This script asks whether the same rules, with NOTHING re-fitted,
earn the same ordering there.

Protocol (fixed before the numbers were seen):
  * scorer: the Binance monthly q90 regressor (causal_pct.score logic) trained
    on Binance months < M, applied to venue month M; the three Binance-only
    order-flow features are NaN on other venues exactly as live sees them;
  * pool: within venue-month percentile >= 0.85 (the agent's own pool rule);
  * entry: mid of the bar after the spike; paths from the venue's own klines;
  * policies: BRACKET +15/-15 (24h), TRAIL15 (7d), AGENT v1 = TRAIL15 + cut at
    the SAVED live P(stop) model (live/models/agent_pstop.joblib, Binance-
    trained through 2026-09) > 0.25 at checkpoints >= 30 min;
  * costs: 0.08% round trip + 0.03%/day funding; day bootstrap vs BRACKET;
  * reference: the Binance pool in the same window (the model is IN sample
    there for the P(stop) part -- it is a sanity row, not evidence).

Follow-up added after the first run (K1/K2 hit, K3 ok): CUTB = BRACKET + the same
cut (P(stop) > 0.25, t >= 30). Pre-registered: CUTB is proposed for the shadow only
if CUTB - BRACKET > 0 pooled on the three venues AND on the Binance reference.

Kill criteria (pre-registered):
  K1  pooled 3-venue TRAIL15 - BRACKET mean <= 0          -> trail edge is Binance-only
  K2  pooled 3-venue AGENT v1 - BRACKET mean <= 0         -> agent is Binance-only
  K3  saved P(stop) AUC on venue checkpoints (t>=30) < 0.60 -> the dump model does not transfer
Pass = all three survive with the pooled day-bootstrap lower bound > -0.3pp
(the pool is ~300 spikes; a CI excluding zero is not expected at this size).
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import json
import warnings

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.metrics import roc_auc_score

from live.agent_features import CHECKPOINTS, checkpoint_features, still_open
from live.model import PARAMS, BIG_QUANTILE
from predict5 import FEATS
from research.agent.build_paths import build
from vss.config import OUT_DIR

warnings.filterwarnings("ignore")
ALL = FEATS + ["same_min", "same_5min"]
VENUES = ["bybit", "okx", "aster"]
POOL_PCT, UP, DN, TR = 0.85, 0.15, -0.15, 0.15
THETA, CUT_FROM = 0.25, 30
FEE, FUND, DAYB = 0.0008, 0.0003, 1440
WINDOW = (pd.Timestamp("2026-07-17", tz="UTC").value // 10**6, pd.Timestamp("2026-10-18", tz="UTC").value // 10**6)


def month_of(ts):
    return pd.to_datetime(ts, unit="ms", utc=True).dt.strftime("%Y-%m")


def score_with_binance(V: pd.DataFrame, B: pd.DataFrame) -> pd.DataFrame:
    """Binance-trained monthly scorer applied to venue rows; pct = within venue-month rank."""
    V = V.copy(); V["month"] = month_of(V.ts); V["score"] = np.nan
    B = B[B[ALL].notna().mean(axis=1) > 0.5].copy(); B["month"] = month_of(B.ts); B["peak24"] = B.max_gain.clip(lower=0)
    for M in sorted(V.month.unique()):
        tr = B[B.month < M]
        m = HistGradientBoostingRegressor(loss="quantile", quantile=BIG_QUANTILE, **PARAMS)
        m.fit(tr[ALL].astype(float), np.log1p(tr.peak24))
        te = V.month == M
        V.loc[te, "score"] = m.predict(V.loc[te, ALL].astype(float))
        print(f"    {M}: binance train {len(tr):,} -> scored {int(te.sum())}", flush=True)
    V["pct_period"] = V.groupby("month").score.rank(pct=True)
    return V


def outcomes(H, L, C, V, P, pre, model, feats_cols):
    """Per-spike net returns under BRACKET / TRAIL15 / AGENT v1 + checkpoint rows for the AUC."""
    k0 = pre + 2; pe = P.entry_rel.to_numpy()
    hi = (1 + H[:, k0:])/(1 + pe[:, None]) - 1; lo = (1 + L[:, k0:])/(1 + pe[:, None]) - 1
    cl = (1 + C[:, k0:])/(1 + pe[:, None]) - 1; vol = V[:, k0:]
    n = len(P); brk = np.full(n, np.nan); trl = np.full(n, np.nan); agt = np.full(n, np.nan); cut = np.zeros(n, bool); rows = []
    cutb = np.full(n, np.nan); cutb_f = np.zeros(n, bool)
    X = P[feats_cols].reset_index(drop=True)
    for i in range(n):
        h24, l24 = hi[i, :DAYB], lo[i, :DAYB]
        if np.isnan(h24).sum() > 40:
            continue
        u = np.flatnonzero(h24 >= UP); d = np.flatnonzero(l24 <= DN)
        fu = u[0] if len(u) else None; fd = d[0] if len(d) else None
        if fd is not None and (fu is None or fd <= fu):
            brk[i] = DN - FEE - FUND*(fd+1)/DAYB
        elif fu is not None:
            brk[i] = UP - FEE - FUND*(fu+1)/DAYB
        else:
            last = np.flatnonzero(~np.isnan(cl[i, :DAYB]))[-1]; brk[i] = cl[i, last] - FEE - FUND*(last+1)/DAYB
        y = int(fd is not None and (fu is None or fd <= fu))
        hh, ll = hi[i], lo[i]; ok = ~np.isnan(hh); hh, ll = hh[ok], ll[ok]; cc = cl[i][ok]
        peak_prev = np.concatenate([[0.0], np.maximum.accumulate(hh)[:-1]])
        br = np.flatnonzero(ll <= peak_prev - TR)
        if len(br):
            j = br[0]; trl[i] = peak_prev[j] - TR - FEE - FUND*(j+1)/DAYB
        else:
            j = len(hh); trl[i] = cc[-1] - FEE - FUND*len(hh)/DAYB
        agt[i] = trl[i]; cutb[i] = brk[i]
        for t in CHECKPOINTS:
            if t - 1 >= len(cc) or (fu is not None and fu < t) or (fd is not None and fd < t):
                continue
            f = checkpoint_features(hi[i], lo[i], cl[i], vol[i], t)
            if f is None:
                continue
            x = pd.DataFrame([{**f, **X.iloc[i].to_dict()}])[model["features"]].astype(float)
            p = float(model["model"].predict_proba(x)[:, 1][0])
            rows.append({"i": i, "t": t, "p": p, "y_stop": y})
            if p > THETA and t >= CUT_FROM and still_open(hi[i], lo[i], t, UP, DN):
                if not cut[i] and j > t - 1:
                    agt[i] = cl[i, t-1] - FEE - FUND*t/DAYB; cut[i] = True
                if not cutb_f[i]:
                    cutb[i] = cl[i, t-1] - FEE - FUND*t/DAYB; cutb_f[i] = True
    return brk, trl, agt, cut, pd.DataFrame(rows), cutb


def boot(diff, day, n_=2000, seed=0):
    rng = np.random.default_rng(seed); d = pd.Series(diff).groupby(day).agg(["sum", "size"]); out = []
    for _ in range(n_):
        s = d.loc[rng.choice(d.index, len(d), replace=True)]; out.append(s["sum"].sum()/s["size"].sum())
    return float(np.mean(out)), float(np.percentile(out, 2.5)), float(np.percentile(out, 97.5))


def summarize(name, P, brk, trl, agt, cut, R, cutb):
    ok = ~np.isnan(brk); P = P[ok].reset_index(drop=True); brk, trl, agt, cut, cutb = brk[ok], trl[ok], agt[ok], cut[ok], cutb[ok]
    day = (P.ts // 86_400_000).to_numpy()
    wdl = P.res10.value_counts(normalize=True).reindex(["win", "timeout", "stop"]).fillna(0).to_numpy()
    o = {"name": name, "n": int(len(P)), "days": int(len(np.unique(day))),
         "ev_bracket": float(brk.mean()), "win_bracket": float((brk > 0).mean()),
         "ev_trail": float(trl.mean()), "win_trail": float((trl > 0).mean()),
         "ev_agent": float(agt.mean()), "win_agent": float((agt > 0).mean()), "cut_share": float(cut.mean()),
         "user_wdl": [float(x) for x in wdl]}
    o["trail_vs_bracket"] = boot(trl - brk, day); o["agent_vs_bracket"] = boot(agt - brk, day); o["agent_vs_trail"] = boot(agt - trl, day)
    o["ev_cutb"] = float(cutb.mean()); o["win_cutb"] = float((cutb > 0).mean()); o["cutb_vs_bracket"] = boot(cutb - brk, day)
    R30 = R[R.t >= 30]
    o["auc_pstop_t30"] = float(roc_auc_score(R30.y_stop, R30.p)) if R30.y_stop.nunique() > 1 and len(R30) > 30 else None
    o["auc_pstop_all"] = float(roc_auc_score(R.y_stop, R.p)) if R.y_stop.nunique() > 1 and len(R) > 30 else None
    f = lambda b: f"{b[0]*100:+.2f}pp [{b[1]*100:+.2f},{b[2]*100:+.2f}]"
    print(f"  {name:<22} n={o['n']:>4} days={o['days']:>3}  BRACKET {o['ev_bracket']*100:+.2f}% (win {o['win_bracket']*100:.0f}%)  "
          f"TRAIL15 {o['ev_trail']*100:+.2f}%  AGENT {o['ev_agent']*100:+.2f}% (cut {o['cut_share']*100:.0f}%)  "
          f"W/D/L {wdl[0]*100:.0f}/{wdl[1]*100:.0f}/{wdl[2]*100:.0f}")
    print(f"  {'':<22} trail-bracket {f(o['trail_vs_bracket'])}   agent-bracket {f(o['agent_vs_bracket'])}   agent-trail {f(o['agent_vs_trail'])}   "
          f"P(stop) AUC t>=30 {o['auc_pstop_t30'] if o['auc_pstop_t30'] is None else round(o['auc_pstop_t30'], 3)}")
    print(f"  {'':<22} CUTB (bracket + cut) {o['ev_cutb']*100:+.2f}% (win {o['win_cutb']*100:.0f}%)   cutb-bracket {f(o['cutb_vs_bracket'])}", flush=True)
    return o, (P, brk, trl, agt, cut, R, cutb)


def main() -> int:
    model = joblib.load(_pl.Path(__file__).resolve().parents[2] / "live" / "models" / "agent_pstop.joblib")
    feats_cols = [c for c in model["features"] if c not in model["path_features"]]      # FEATS + pct_period
    B = pd.read_parquet(OUT_DIR / "backfill_spikes.parquet")
    results = {}; pooled = []
    for v in VENUES:
        print(f"\n== {v}")
        Vr = pd.read_parquet(OUT_DIR / f"backfill_spikes_{v}.parquet")
        Vr = Vr[Vr.res15.notna()]
        S = score_with_binance(Vr, B)
        P = S[S.pct_period >= POOL_PCT].sort_values("ts").reset_index(drop=True)
        print(f"  pool >= {POOL_PCT}: {len(P)} of {len(S)}")
        O, H, L, C, Vv, P = build(P, v)
        print(f"  paths: {len(P)} with a contiguous 24h+ path")
        if len(P) < 20:
            print("  too few; skipped"); continue
        brk, trl, agt, cut, R, cutb = outcomes(H, L, C, Vv, P, 30, model, feats_cols)
        results[v], parts = summarize(v, P, brk, trl, agt, cut, R, cutb); pooled.append(parts)
    # pooled 3 venues
    print("\n== pooled (bybit+okx+aster)")
    P = pd.concat([p[0] for p in pooled], ignore_index=True)
    cat = lambda k: np.concatenate([p[k] for p in pooled])
    R = pd.concat([p[5] for p in pooled], ignore_index=True)
    results["pooled"], _ = summarize("3 venues pooled", P, cat(1), cat(2), cat(3), cat(4), R, cat(6))
    # binance reference, same window (P(stop) model is in sample here)
    print("\n== binance reference, same window (P(stop) IN sample -- sanity only)")
    z = np.load(OUT_DIR / "agent_paths.npz"); Pb = pd.read_parquet(OUT_DIR / "agent_pool.parquet")
    m = ((Pb.ts >= WINDOW[0]) & (Pb.ts < WINDOW[1])).to_numpy()
    brk, trl, agt, cut, Rb, cutb = outcomes(z["H"][m], z["L"][m], z["C"][m], z["V"][m], Pb[m].reset_index(drop=True), int(z["pre"]), model, feats_cols)
    results["binance_ref"], _ = summarize("binance (in-sample ref)", Pb[m].reset_index(drop=True), brk, trl, agt, cut, Rb, cutb)
    # CUTB on the full 24-month Binance pool, walk-forward would need monthly P(stop) models; here: months AFTER the
    # saved model's training window do not exist, so report the in-sample number clearly labelled
    brk, trl, agt, cut, Rb, cutb = outcomes(z["H"], z["L"], z["C"], z["V"], Pb, int(z["pre"]), model, feats_cols)
    results["binance_24m_insample"], _ = summarize("binance 24m (IN sample)", Pb, brk, trl, agt, cut, Rb, cutb)
    # verdict against the pre-registered criteria
    pr = results["pooled"]
    k1 = pr["trail_vs_bracket"][0] <= 0; k2 = pr["agent_vs_bracket"][0] <= 0; k3 = (pr["auc_pstop_t30"] or 0) < 0.60
    lb_ok = pr["trail_vs_bracket"][1] > -0.003 and pr["agent_vs_bracket"][1] > -0.003
    verdict = "PASS" if not (k1 or k2 or k3) and lb_ok else "FAIL"
    results["verdict"] = {"K1_trail_not_positive": bool(k1), "K2_agent_not_positive": bool(k2), "K3_auc_below_0.60": bool(k3), "lower_bounds_ok": bool(lb_ok), "verdict": verdict}
    print(f"\nVERDICT {verdict}: K1 {'hit' if k1 else 'ok'}  K2 {'hit' if k2 else 'ok'}  K3 {'hit' if k3 else 'ok'}  lower bounds {'ok' if lb_ok else 'too wide/negative'}")
    (OUT_DIR / "second_market.json").write_text(json.dumps(results, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
