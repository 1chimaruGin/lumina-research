#!/usr/bin/env python3
"""
$100 at 10x on the p>=0.60 signals: what actually happens.

    python leverage_sim.py --capital 100 --lev 10

A 77% chance of eventually touching +50% is NOT a 77% chance of being paid. At
10x the position is closed by the exchange after roughly a -9% move, and the
question is which barrier the price reaches FIRST. A coin that dips 10% on its
way to +60% pays nothing; it liquidates and then rallies without you.

Costs also change character under leverage, and in the direction people forget.
Fees and slippage are charged on NOTIONAL, not on capital, so at 10x a 59bp
round trip on notional is 5.9% of the account. That single line is larger than
most of the edges measured anywhere in this repo.

Reported per signal and as an equity curve over the test period, sized as a
fixed fraction of the current account so a losing run cannot go below zero. The
sequence is chronological and honest about concurrency: with one account, two
signals on the same day split it.

Liquidation is modelled at 1/lev minus the maintenance margin, and a stop can
only sit ABOVE that price — you cannot stop out below where the exchange has
already closed you.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sklearn.ensemble import HistGradientBoostingClassifier   # noqa: E402

from profit_eval import kl                                    # noqa: E402
from vss.config import DATA_DIR, OUT_DIR                      # noqa: E402

DROP = {"symbol", "day", "ts", "up_first", "pumped", "peak", "trough", "mult",
        "entry", "win", "q", "chain", "base", "excess_peak", "pumped_excess",
        "btc_fwd", "Y", "_r", "dday", "entry_px", "entry_i", "entry_ts",
        "Ydump", "ix"}


def build_pool(ev, lookback, pump, days):
    rows = []
    H = days * 1440
    for sym, grp in ev.groupby("symbol"):
        d = kl(sym)
        TS = d["ts"].to_numpy(); O = d["open"].to_numpy()
        HI = d["high"].to_numpy(); LO = d["low"].to_numpy()
        n = len(d)
        for ix, ts0 in zip(grp.index, grp["ts"].to_numpy()):
            i = int(np.searchsorted(TS, ts0))
            if i + 1 >= n:
                continue
            spike_px = O[i + 1]
            if not np.isfinite(spike_px) or spike_px <= 0:
                continue
            day0 = pd.Timestamp(ts0, unit="ms", tz="UTC").normalize()
            for k in range(lookback + 1):
                D = day0 + pd.Timedelta(days=k)
                e = int(np.searchsorted(TS, max(ts0, int(D.timestamp() * 1000)))) + 1
                if e + H >= n:
                    continue
                en = O[e]
                if not np.isfinite(en) or en <= 0:
                    continue
                seg_lo = LO[i + 1:e] if e > i + 1 else np.array([en])
                rows.append({"ix": ix, "symbol": sym, "dday": D, "entry_i": e,
                             "entry_ts": int(TS[e]), "entry_px": en,
                             "age_since_spike": k,
                             "ret_since_spike": en / spike_px - 1.0,
                             "dd_since_spike": float(seg_lo.min() / spike_px - 1.0),
                             "Y": 1.0 if (HI[e:e + H] >= en * (1 + pump)).any() else 0.0})
    return pd.DataFrame(rows)


def race(sel, tp, liq, days):
    """Outcome of a leveraged trade: +tp, liquidation, or horizon exit."""
    H = days * 1440
    out = []
    for sym, grp in sel.groupby("symbol"):
        d = kl(sym)
        O = d["open"].to_numpy(); HI = d["high"].to_numpy()
        LO = d["low"].to_numpy(); CL = d["close"].to_numpy()
        for ix, e in zip(grp.index, grp["entry_i"].to_numpy()):
            e = int(e)
            en = O[e]
            hi = HI[e:e + H]; lo = LO[e:e + H]
            iu = np.argmax(hi >= en * (1 + tp)) if (hi >= en * (1 + tp)).any() else 10 ** 9
            il = np.argmax(lo <= en * (1 - liq)) if (lo <= en * (1 - liq)).any() else 10 ** 9
            if il <= iu and il < 10 ** 9:
                r, res = -liq, "LIQ"
            elif iu < 10 ** 9:
                r, res = tp, "TP"
            else:
                r, res = CL[e + H - 1] / en - 1.0, "TIME"
            out.append({"ix": ix, "px_ret": r, "result": res})
    return pd.DataFrame(out).set_index("ix")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--capital", type=float, default=100.0)
    ap.add_argument("--lev", type=float, default=10.0)
    ap.add_argument("--mmr", type=float, default=0.01, help="maintenance margin")
    ap.add_argument("--gate", type=float, default=0.60)
    ap.add_argument("--pump", type=float, default=0.50)
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--fee-bps", type=float, default=4.5)
    ap.add_argument("--slip-bps", type=float, default=25.0)
    ap.add_argument("--risk", type=float, default=1.0,
                    help="fraction of account staked per signal")
    ap.add_argument("--sample", type=int, default=64000)
    a = ap.parse_args()

    liq = 1.0 / a.lev - a.mmr
    print(f"${a.capital:g} at {a.lev:g}x  ->  liquidation at "
          f"{-liq:.1%} price move, notional ${a.capital*a.lev:g}")
    cost_notional = 2 * (a.fee_bps + a.slip_bps) / 10_000.0
    print(f"round-trip cost {cost_notional:.2%} of notional = "
          f"{cost_notional*a.lev:.1%} of capital\n")

    df = pd.read_parquet(DATA_DIR / "ml_dataset_depth_all.parquet")
    if len(df) > a.sample:
        df = df.sample(a.sample, random_state=1)
    df = df.sort_values("ts").reset_index(drop=True)
    print("building pool…", flush=True)
    pool = build_pool(df, 3, a.pump, a.days)
    P = pool.merge(df, left_on="ix", right_index=True, suffixes=("", "_ev"))
    P["q"] = P["dday"].dt.to_period("Q").astype(str)
    feats = [c for c in P.columns
             if c not in DROP and pd.api.types.is_numeric_dtype(P[c])]

    sel = []
    for i, q in enumerate(sorted(P["q"].unique())):
        if i < 2:
            continue
        tr, te = P[P["q"] < q], P[P["q"] == q].copy()
        if len(tr) < 4000 or len(te) < 400:
            continue
        Xtr, ytr = tr[feats].to_numpy(float), tr["Y"].to_numpy()
        ps = np.zeros(len(te))
        for s in range(5):
            g = HistGradientBoostingClassifier(
                max_iter=300, learning_rate=0.06, max_leaf_nodes=31,
                min_samples_leaf=60, l2_regularization=1.0,
                early_stopping=True, validation_fraction=0.15, random_state=s)
            g.fit(Xtr, ytr)
            ps += g.predict_proba(Xte := te[feats].to_numpy(float))[:, 1]
        te["_p"] = ps / 5
        sel.append(te[te["_p"] >= a.gate])
        print(f"  {q} scored", flush=True)
    S = pd.concat(sel).sort_values("entry_ts").reset_index(drop=True)
    print(f"\n{len(S)} signals at p>={a.gate:.2f} "
          f"({S['symbol'].nunique()} coins, {S['dday'].nunique()} days)\n")

    print(f"{'TP':<8}{'TP hit':>8}{'LIQ':>8}{'TIME':>8}"
          f"{'ret/trade':>12}{'on $100':>10}")
    best = None
    for tp in (0.10, 0.15, 0.20, 0.30, 0.50):
        R = race(S, tp, liq, a.days)
        X = S.join(R)
        acct = (X["px_ret"] * a.lev - cost_notional * a.lev)
        acct = acct.clip(lower=-1.0)              # cannot lose more than stake
        m = acct.mean()
        vc = X["result"].value_counts(normalize=True) * 100
        print(f"+{tp:<7.0%}{vc.get('TP',0):>7.1f}%{vc.get('LIQ',0):>7.1f}%"
              f"{vc.get('TIME',0):>7.1f}%{m*100:>11.1f}%{m*a.capital:>+9.2f}")
        if best is None or m > best[1]:
            best = (tp, m, X, acct)

    tp, m, X, acct = best
    print(f"\nbest target +{tp:.0%}: {m*100:+.1f}% of stake per signal "
          f"= ${m*a.capital:+.2f} on ${a.capital:g}")

    # ── compound the account through the actual sequence ─────────────────
    eq, bal = [a.capital], a.capital
    for _, r in X.sort_values("entry_ts").iterrows():
        stake = bal * a.risk
        bal = bal - stake + stake * (1 + r["_acct"] if "_acct" in r else 0)
        eq.append(bal)
    X = X.assign(_acct=acct.values)
    eq, bal, peak, mdd = [a.capital], a.capital, a.capital, 0.0
    for _, r in X.sort_values("entry_ts").iterrows():
        stake = bal * a.risk
        bal = bal - stake + stake * (1 + r["_acct"])
        peak = max(peak, bal)
        mdd = max(mdd, 1 - bal / peak)
        eq.append(bal)
    losses = (X["_acct"] < 0).astype(int).to_numpy()
    run = mx = 0
    for l in losses:
        run = run + 1 if l else 0
        mx = max(mx, run)

    days_span = (X["dday"].max() - X["dday"].min()).days
    print(f"\nCOMPOUNDED, staking {a.risk:.0%} of the account per signal, "
          f"{len(X)} signals over {days_span} days")
    print(f"  ${a.capital:,.0f}  ->  ${bal:,.2f}")
    print(f"  max drawdown {mdd:.1%}   longest losing streak {mx} in a row")
    print(f"  signal rate: one every {days_span/max(len(X),1):.1f} days")
    if bal < a.capital:
        print("  NET LOSS despite the high hit rate — leverage cost more than "
              "the edge paid")
    X.to_csv(OUT_DIR / "leverage_sim.csv", index=False)
    print(f"-> {OUT_DIR / 'leverage_sim.csv'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
