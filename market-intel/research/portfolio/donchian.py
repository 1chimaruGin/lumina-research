#!/usr/bin/env python3
"""§4.58 Donchian trend-following portfolio on Binance perps (turtle sizing, costs, funding). Kill criteria: RESEARCH.md §4.58."""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))
import json
import numpy as np
import pandas as pd
from intraday_reversal import stats
from vss.config import OUT_DIR

DAY = 86_400_000
COST = 0.0010
DEV0, DEV1 = "2025-03", "2026-10"


def panel():
    D = pd.read_parquet(OUT_DIR / "daily_bars_um.parquet")
    D = D[D.bars >= 1380]
    P = {c: D.pivot(index="day", columns="symbol", values=c).sort_index() for c in ("close", "high", "low", "qv")}
    full = pd.RangeIndex(P["close"].index.min(), P["close"].index.max() + 1)
    P = {k: v.reindex(full) for k, v in P.items()}
    F = pd.read_parquet(OUT_DIR / "funding_bin.parquet"); F["day"] = F.ts // DAY
    P["fund"] = F.groupby(["day", "symbol"]).rate.sum().unstack().reindex(index=full, columns=P["close"].columns).fillna(0.0)
    return P


def run(P, n_in, n_out, shorts):
    C, H, L, Q, FU = P["close"], P["high"], P["low"], P["qv"], P["fund"]
    hh = H.shift(1).rolling(n_in, min_periods=n_in).max(); ll = L.shift(1).rolling(n_in, min_periods=n_in).min()
    xl = L.shift(1).rolling(n_out, min_periods=n_out).min(); xh = H.shift(1).rolling(n_out, min_periods=n_out).max()
    tr = pd.concat([H - L, (H - C.shift(1)).abs(), (L - C.shift(1)).abs()]).groupby(level=0).max()
    atr = tr.rolling(20, min_periods=20).mean()
    age = C.notna().cumsum(); liq = Q.rolling(20, min_periods=15).median()
    elig = (age >= 60) & (liq >= 1e7)
    E, pos, out = 100.0, {}, []
    days = C.index
    Cv, hhv, llv, xlv, xhv, atv, elv, fuv = (x.to_numpy() for x in (C, hh, ll, xl, xh, atr, elig, FU))
    cols = list(C.columns); ci = {s: i for i, s in enumerate(cols)}
    for k in range(1, len(days)):
        E0 = E; pnl = 0.0; c, c0 = Cv[k], Cv[k-1]
        for s, (side, notional) in list(pos.items()):
            i = ci[s]
            if not np.isfinite(c[i]) or not np.isfinite(c0[i]):
                continue
            r = c[i]/c0[i] - 1
            pnl += side*notional*r - side*notional*fuv[k, i]
            pos[s] = (side, notional*(1 + r))
        E += pnl
        for s, (side, notional) in list(pos.items()):          # exits
            i = ci[s]
            if not np.isfinite(c[i]) or (side > 0 and c[i] < xlv[k, i]) or (side < 0 and c[i] > xhv[k, i]):
                E -= COST*abs(notional); del pos[s]
        gross = sum(abs(n) for _, n in pos.values())
        cand = []
        for i in np.flatnonzero(elv[k] & np.isfinite(c) & np.isfinite(atv[k]) & (atv[k] > 0)):
            s = cols[i]
            if s in pos:
                continue
            if c[i] > hhv[k, i]:
                cand.append((s, 1, i))
            elif shorts and c[i] < llv[k, i]:
                cand.append((s, -1, i))
        for s, side, i in cand:
            size = min(0.01*E/(atv[k, i]/c[i]), 0.20*E)
            if gross + size > 3*E or size <= 0:
                continue
            pos[s] = (side, size); gross += size; E -= COST*size
        out.append({"day": int(days[k]), "net": (E - E0)/E0 if E0 > 0 else 0.0, "n": len(pos), "gross": gross/E if E > 0 else 0})
        if E <= 1:
            break
    B = pd.DataFrame(out).set_index("day"); B["month"] = pd.to_datetime(B.index*DAY, unit="ms").strftime("%Y-%m")
    return B


def main() -> int:
    P = panel()
    res = {}
    for lab, n_in, n_out, sh in (("long_20_10", 20, 10, False), ("longshort_20_10", 20, 10, True), ("long_55_20", 55, 20, False)):
        B = run(P, n_in, n_out, sh)
        print(f"\n=== {lab}: avg positions {B.n.mean():.1f}, avg gross {B.gross.mean():.2f}x ===")
        for per, msk in (("DEV", (B.month >= DEV0) & (B.month < DEV1)), ("PRE", B.month < DEV0), ("OCT-NOV", B.month >= DEV1)):
            if msk.sum() >= 10:
                res[f"{lab}_{per}"] = stats(B[msk], "net", f"{per} net (base size; 2x/3x columns = scaled)")
    p = res["long_20_10_DEV"]
    passed = bool(p["lo"] > 0 and p["sharpe"] >= 1.0 and all(v > 0 for v in p["years"].values()))
    print("\nVERDICT (long-only 20/10, dev):", "PASS" if passed else "FAIL")
    res["pass"] = passed
    (OUT_DIR / "donchian.json").write_text(json.dumps(res, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
