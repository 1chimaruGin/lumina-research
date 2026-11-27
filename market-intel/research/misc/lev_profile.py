#!/usr/bin/env python3
"""
The race you are ACTUALLY in at 10x leverage.

    python lev_profile.py --liq 0.09 --days 14

Every barrier result in this repo is symmetric: +X% before -X%. That framing was
chosen because it cancels volatility and isolates direction, which is the right
scientific control — but it does not describe the trade. At 10x, a -9% price
move is liquidation and a +10% move doubles capital. The barriers are wildly
asymmetric, and asymmetry changes the answer: a selector that picks big movers
is HELPED by a symmetric test and HURT by this one, because the downside barrier
arrives first for a mover far more often than the upside pays for it.

So this measures P(+U% before -liq%) over a grid of upside targets, for the NB
top-K picks and for the cohort they were drawn from, and converts each into
account terms at the given leverage. `surv%` is simply how often you were not
liquidated first.

No stop-loss is modelled below the liquidation price because there is nothing to
model: at 10x the exchange closes the position for you.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ensemble_tune import fire_matrix, fit, kl              # noqa: E402
from vss.config import DATA_DIR, OUT_DIR                    # noqa: E402


def race(ev: pd.DataFrame, ups: list[float], liq: float, days: int) -> dict:
    """{up: 1 if +up touched before -liq, else 0} — one pass per path."""
    H = days * 1440
    out = {u: np.full(len(ev), np.nan) for u in ups}
    pos = {ix: k for k, ix in enumerate(ev.index)}
    for sym, grp in ev.groupby("symbol"):
        d = kl(sym)
        TS = d["ts"].to_numpy(); O = d["open"].to_numpy()
        HI = d["high"].to_numpy(); LO = d["low"].to_numpy()
        for ix, ts0 in zip(grp.index, grp["ts"].to_numpy()):
            i = int(np.searchsorted(TS, ts0)); e = i + 1
            if e + H >= len(d):
                continue
            en = O[e]
            if not np.isfinite(en) or en <= 0:
                continue
            hi = HI[e:e + H]; lo = LO[e:e + H]
            k = pos[ix]
            dn = en * (1 - liq)
            il = np.argmax(lo <= dn) if (lo <= dn).any() else 10 ** 9
            for u in ups:
                up = en * (1 + u)
                iu = np.argmax(hi >= up) if (hi >= up).any() else 10 ** 9
                out[u][k] = 1.0 if iu < il else 0.0
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--liq", type=float, default=0.09, help="liquidation move")
    ap.add_argument("--lev", type=float, default=10.0)
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--sample", type=int, default=25000)
    ap.add_argument("--top-k", type=int, default=3)
    a = ap.parse_args()

    df = pd.read_parquet(DATA_DIR / "ml_dataset_depth_all.parquet")
    if len(df) > a.sample:
        df = df.sample(a.sample, random_state=1)
    df = df.sort_values("ts").reset_index(drop=True)
    print(f"{len(df):,} spike-days | liq -{a.liq:.0%} at {a.lev:g}x | "
          f"{a.days}d horizon\n", flush=True)

    # label for fitting: the same symmetric target the weights were fitted on
    sym20 = race(df, [0.20], 0.20, a.days)[0.20]
    df["Y"] = sym20
    df = df[np.isfinite(df["Y"])].reset_index(drop=True)

    ups = [0.10, 0.15, 0.20, 0.30, 0.50, 1.00]
    R = race(df, ups, a.liq, a.days)
    for u in ups:
        df[f"u{int(u*100)}"] = R[u]

    df["q"] = df["day"].dt.to_period("Q").astype(str)
    quarters = sorted(df["q"].unique())
    picks, cohorts = [], []
    for i, q in enumerate(quarters):
        if i < 2:
            continue
        tr, te = df[df["q"] < q], df[df["q"] == q].copy()
        if len(tr) < 3000 or len(te) < 300:
            continue
        cuts, wts, size = fit(tr, tr["Y"].to_numpy(), [0.20], tune=False)
        F = fire_matrix(te, cuts)
        w = np.array([wts.get(c, 0.0) / size.get(c, 1.0) for c in F.columns])
        te["_s"] = F.to_numpy().astype(float) @ w
        picks.append(te.sort_values("_s", ascending=False)
                       .groupby("day").head(a.top_k))
        cohorts.append(te)
    P = pd.concat(picks)
    C = pd.concat(cohorts)

    rows = []
    for u in ups:
        c = f"u{int(u*100)}"
        for lab, x in (("cohort", C), (f"NB top-{a.top_k}", P)):
            s = x[c].dropna()
            if s.empty:
                continue
            surv = s.mean() * 100
            # account terms: win pays +u*lev, loss is the whole stake
            ev_acct = surv / 100 * u * a.lev - (1 - surv / 100) * 1.0
            rows.append({"target": f"+{u:.0%}", "set": lab, "n": len(s),
                         "surv%": surv, "acct_win%": u * a.lev * 100,
                         "EV_per_1_staked": ev_acct})
    T = pd.DataFrame(rows)
    T.to_csv(OUT_DIR / "lev_profile.csv", index=False)
    piv = T.pivot_table(index="target", columns="set", values="surv%",
                        sort=False)
    print(f"P(reach target BEFORE -{a.liq:.0%} liquidation), %")
    print(piv.to_string(float_format=lambda v: f"{v:6.2f}"))
    print(f"\nEV per 1.0 staked at {a.lev:g}x "
          f"(win pays target x {a.lev:g}, loss pays -1.0)")
    piv2 = T.pivot_table(index="target", columns="set",
                         values="EV_per_1_staked", sort=False)
    print(piv2.to_string(float_format=lambda v: f"{v:+6.3f}"))

    best = T[T["set"].str.startswith("NB")].sort_values(
        "EV_per_1_staked", ascending=False).iloc[0]
    print(f"\nbest NB setting: {best['target']} -> survives {best['surv%']:.1f}%"
          f", EV {best['EV_per_1_staked']:+.3f} per 1.0 staked")
    print("(EV ignores fees, funding and slippage, so treat it as an "
          "upper bound)")
    print(f"-> {OUT_DIR / 'lev_profile.csv'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
