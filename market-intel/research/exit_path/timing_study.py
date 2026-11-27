#!/usr/bin/env python3
"""
When do the peak, the worst-before and the worst-after actually happen -- and
is there anything left for a live model to say five minutes in?

    python timing_study.py

Three questions, in order, because each one only matters if the last was yes:

1. TIMING. From the stored minute paths: how long after entry does the peak
   land, how long until the worst drawdown before it, and the worst after it.
   Split by whether the trade was a hit, because "when" is only useful if the
   good and bad cases differ.

2. HEADROOM. At 5, 15, 30, 60, 120, 240 minutes: what share of trades have
   already made their peak (nothing left to decide), and for the rest, how much
   is still to come. If most of the move is over by minute 5 there is no live
   model to build.

3. SIGNAL. At each checkpoint, does the path SO FAR predict the peak still to
   come, over and above the entry features alone? Walk-forward, honest: the
   model sees minutes 0..m and nothing after. If path-so-far adds no AUC, a
   five-minute model is a dashboard, not a decision tool.
"""

from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import argparse
import json
import warnings

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import roc_auc_score

from rank_harness import FIRST_TEST, GB
from rank_live import LIVE
from vss.config import OUT_DIR

warnings.filterwarnings("ignore")
HI, LO, CL = 0, 1, 2
CHECKPOINTS = (5, 15, 30, 60, 120, 240)


def path_times(A, idx):
    """Peak / worst-before / worst-after, magnitude and minute, per spike."""
    out = []
    for k in idx:
        P = A[k]
        m = ~np.isnan(P[:, HI])
        if not m.any():
            out.append(None)
            continue
        h, l = P[m, HI], P[m, LO]
        tp = int(np.argmax(h))
        pre = int(np.argmin(l[:tp + 1]))
        post = int(np.argmin(l[tp:])) + tp
        out.append({"peak": float(h[tp] - 1), "t_peak": tp + 1,
                    "wpre": float(l[pre] - 1), "t_wpre": pre + 1,
                    "wpost": float(l[post] - 1), "t_wpost": post + 1,
                    "bars": int(m.sum())})
    return pd.DataFrame([o for o in out if o],
                        index=[k for k, o in zip(idx, out) if o])


def pct(s, q):
    return float(np.percentile(s, q))


def describe(D, name):
    print(f"  {name:<14}{len(D):>6}"
          f"{pct(D.t_peak, 25):>9.0f}{pct(D.t_peak, 50):>8.0f}{pct(D.t_peak, 75):>8.0f}"
          f"{pct(D.t_wpre, 50):>10.0f}{pct(D.t_wpost, 50):>11.0f}"
          f"{D.peak.median():>10.1%}{D.wpre.median():>9.1%}{D.wpost.median():>10.1%}")


def checkpoint_frame(A, idx, m):
    """What is knowable at minute m, and what is still to come after it."""
    rows = []
    for k in idx:
        P = A[k]
        seg = P[:m]
        seg = seg[~np.isnan(seg[:, HI])]
        rest = P[m:]
        rest = rest[~np.isnan(rest[:, HI])]
        if len(seg) < max(3, m//4) or not len(rest):
            rows.append(None)
            continue
        now = float(seg[-1, CL])
        h_so, l_so = seg[:, HI].max(), seg[:, LO].min()
        # everything below is measured from the CURRENT price, which is what a
        # live decision at minute m is actually about
        rows.append({
            "i": k, "now": now,
            "up_so": float(h_so - 1), "dn_so": float(l_so - 1),
            "ret_so": float(now - 1),
            "pos_so": float((now - l_so)/(h_so - l_so)) if h_so > l_so else 0.5,
            "vol_so": float(np.std(np.diff(seg[:, CL]))) if len(seg) > 2 else np.nan,
            "peaked": int(seg[:, HI].max() >= P[~np.isnan(P[:, HI])][:, HI].max() - 1e-12),
            "fut_peak": float(rest[:, HI].max()/now - 1),
            "fut_worst": float(rest[:, LO].min()/now - 1),
            "t_fut_peak": int(np.argmax(rest[:, HI])) + 1,
        })
    return pd.DataFrame([r for r in rows if r])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--min-pct", type=float, default=0.80)
    a = ap.parse_args()

    F = pd.read_csv(OUT_DIR / "feat50.csv")
    F["i"] = np.arange(len(F))
    S = pd.read_parquet(OUT_DIR / "logpk_pct.parquet").dropna(subset=["pct"])
    M = F.merge(S[["symbol", "ts", "pct"]], on=["symbol", "ts"], how="inner")
    M = M[M.pct >= a.min_pct].sort_values("ts").reset_index(drop=True)
    M["month"] = pd.to_datetime(M.date).dt.strftime("%Y-%m")
    A = np.load(OUT_DIR / "feat50_paths.npy", mmap_mode="r")
    idx = M.i.to_numpy()
    print(f"\n  {len(M)} spikes with score >= {a.min_pct:.2f}, "
          f"{M.date.min()} -> {M.date.max()}")

    # ---------------------------------------------------------- 1. timing --
    D = path_times(A, idx)
    D = D.join(M.set_index("i")[["date", "month", "pct", "symbol", "ts"]], how="left")
    D["hit"] = (D.peak > 0.05) & (D.wpre >= -0.05)
    print("\n  1. WHEN THINGS HAPPEN (minutes after entry)")
    print(f"  {'group':<14}{'n':>6}{'peak p25':>9}{'p50':>8}{'p75':>8}"
          f"{'wpre p50':>10}{'wpost p50':>11}{'peak':>10}{'wpre':>9}{'wpost':>10}")
    describe(D, "all")
    describe(D[D.hit], "hits")
    describe(D[~D.hit], "misses")
    print(f"\n  peak inside first hour: {(D.t_peak <= 60).mean():.1%}   "
          f"first 4h: {(D.t_peak <= 240).mean():.1%}   "
          f"last 4h of the day: {(D.t_peak >= 1200).mean():.1%}")
    print(f"  worst-before lands before minute 15: {(D.t_wpre <= 15).mean():.1%}; "
          f"for misses {(D[~D.hit].t_wpre <= 15).mean():.1%}")

    # -------------------------------------------------------- 2. headroom --
    print("\n  2. HEADROOM AT EACH CHECKPOINT")
    print(f"  {'minute':<8}{'n':>6}{'already peaked':>16}{'median future peak':>20}"
          f"{'median future worst':>21}{'median t to peak':>18}")
    frames = {}
    for m in CHECKPOINTS:
        C = checkpoint_frame(A, idx, m)
        frames[m] = C
        print(f"  {m:<8}{len(C):>6}{C.peaked.mean():>16.1%}"
              f"{C.fut_peak.median():>20.2%}{C.fut_worst.median():>21.2%}"
              f"{C.t_fut_peak.median():>18.0f}")

    # ---------------------------------------------------------- 3. signal --
    print("\n  3. DOES THE PATH SO FAR ADD ANYTHING? "
          "(AUC for future peak >= +5% from the price at that minute)")
    feats = [f for f in LIVE if f in M.columns]
    print(f"  {'minute':<8}{'n':>6}{'base rate':>11}{'entry only':>12}"
          f"{'+ path so far':>15}{'gain':>8}")
    sig = {}
    for m in CHECKPOINTS:
        C = frames[m].merge(M[["i", "month"] + feats], on="i", how="left")
        C["y"] = (C.fut_peak >= 0.05).astype(int)
        if C.y.nunique() < 2:
            continue
        pcols = ["up_so", "dn_so", "ret_so", "pos_so", "vol_so"]
        auc = {}
        for lab, cols in (("entry", feats), ("both", feats + pcols)):
            s = pd.Series(np.nan, index=C.index, dtype=float)
            for mo in sorted(x for x in C.month.unique() if x >= FIRST_TEST):
                tr, te = C.month < mo, C.month == mo
                if tr.sum() < 300 or not te.any() or C.y[tr].nunique() < 2:
                    continue
                use = [f for f in cols if C.loc[tr, f].nunique(dropna=True) > 1]
                mdl = HistGradientBoostingClassifier(**GB).fit(C.loc[tr, use], C.y[tr])
                s[te] = mdl.predict_proba(C.loc[te, use])[:, 1]
            ok = s.notna()
            auc[lab] = (roc_auc_score(C.y[ok], s[ok])
                        if ok.sum() and C.y[ok].nunique() > 1 else np.nan)
        sig[m] = {"n": int(len(C)), "base": float(C.y.mean()), **auc}
        print(f"  {m:<8}{len(C):>6}{C.y.mean():>11.1%}{auc['entry']:>12.3f}"
              f"{auc['both']:>15.3f}{auc['both'] - auc['entry']:>+8.3f}")

    out = {"n": int(len(M)), "min_pct": a.min_pct,
           "timing": {k: {"t_peak_p50": pct(v.t_peak, 50), "t_wpre_p50": pct(v.t_wpre, 50),
                          "t_wpost_p50": pct(v.t_wpost, 50), "n": int(len(v))}
                      for k, v in (("all", D), ("hits", D[D.hit]), ("misses", D[~D.hit]))},
           "headroom": {m: {"n": int(len(c)), "peaked": float(c.peaked.mean()),
                            "fut_peak_p50": float(c.fut_peak.median())}
                        for m, c in frames.items()},
           "signal": sig}
    (OUT_DIR / "timing_study.json").write_text(json.dumps(out, indent=1, default=float))
    D.to_parquet(OUT_DIR / "timing_paths.parquet", index=False)
    print(f"\n  wrote {OUT_DIR / 'timing_study.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
