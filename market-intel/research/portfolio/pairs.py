#!/usr/bin/env python3
"""§4.50 Pairs stat-arb on liquid Binance perps (weekly formation, hourly trading). Kill criteria: RESEARCH.md §4.50."""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))
import json
import numpy as np
import pandas as pd
from intraday_reversal import hourly, stats
from vss.config import OUT_DIR

HR, DAY = 3_600_000, 86_400_000
COST = 0.0010
DEV0, DEV1 = "2025-03", "2026-10"
NP, FORM, WEEK = 20, 720, 168


def main() -> int:
    P1, C59, QV = hourly()
    h0 = P1.index.min()
    L = np.log(C59); age = P1.notna().cumsum(); qv7 = QV.rolling(168, min_periods=150).sum()
    fwd = (P1.shift(-1)/P1 - 1)
    hours = P1.index.to_numpy()
    # Mondays 00:00 UTC: epoch day 4 was a Monday (1970-01-05)
    mondays = [h for h in hours if (h % 24 == 0) and ((h // 24 - 4) % 7 == 0) and h - h0 >= FORM + 24*60]
    pnl = pd.Series(0.0, index=P1.index); npairs = []
    for m in mondays:
        w = slice(m - FORM, m - 1)
        ok = (age.loc[m - 1] >= 1440) & (qv7.loc[m - 1] >= 1.4e8) & L.loc[w].notna().all()
        syms = ok[ok].index.tolist()
        if len(syms) < 10:
            continue
        Lw = L.loc[w, syms].to_numpy(); R = np.diff(Lw, axis=0)
        Cm = np.corrcoef(R.T); iu = np.triu_indices(len(syms), 1)
        order = np.argsort(-Cm[iu]); chosen = []
        for k in order:
            if Cm[iu][k] < 0.8 or len(chosen) >= NP:
                break
            a, b = iu[0][k], iu[1][k]
            x, y = Lw[:, a], Lw[:, b]
            beta = np.cov(x, y)[0, 1]/np.var(y, ddof=1)
            s = x - beta*y; sd = s - s.mean()
            phi = np.dot(sd[1:], sd[:-1])/np.dot(sd[:-1], sd[:-1])
            if not (0 < phi < 1):
                continue
            hl = -np.log(2)/np.log(phi)
            if 2 <= hl <= 72:
                chosen.append((syms[a], syms[b], beta, s.mean(), s.std()))
        npairs.append(len(chosen))
        tw = range(m, min(m + WEEK, hours[-1]))
        for A, B, beta, mu, sd in chosen:
            wa, wb = 1/(1 + abs(beta)), abs(beta)/(1 + abs(beta)); sb = np.sign(beta)
            pos = 0
            for t in tw:
                la, lb = L.at[t, A], L.at[t, B]
                if np.isnan(la) or np.isnan(lb):
                    continue
                z = (la - beta*lb - mu)/sd
                new = pos
                if pos == 0 and abs(z) >= 2 and abs(z) < 4:
                    new = -1 if z > 0 else 1
                elif pos != 0 and (abs(z) <= 0.5 or abs(z) >= 4 or t == tw[-1]):
                    new = 0
                # position decided at the end of hour t trades at hour t+1's first minute and earns hour t+1 -> t+2
                if new != pos:
                    pnl.at[t + 1] -= COST/NP
                pos = new
                if pos != 0 and t + 1 in fwd.index:
                    ra, rb = fwd.at[t + 1, A], fwd.at[t + 1, B]
                    if np.isfinite(ra) and np.isfinite(rb):
                        pnl.at[t + 1] += pos*(wa*ra - sb*wb*rb)/NP
    D = pnl.groupby(pnl.index // 24).sum().to_frame("net")
    D["month"] = pd.to_datetime(D.index*DAY, unit="ms").strftime("%Y-%m"); D["turn"] = 1.0
    D = D[D.index >= mondays[0] // 24]
    print(f"{len(mondays)} weeks, pairs per week median {np.median(npairs):.0f} (min {min(npairs)}, max {max(npairs)})", flush=True)
    res = {}
    for name, msk in (("DEV", (D.month >= DEV0) & (D.month < DEV1)), ("PRE", D.month < DEV0), ("OCT-NOV", D.month >= DEV1)):
        if msk.sum() >= 10:
            res[name] = stats(D[msk], "net", f"{name} net")
    p = res["DEV"]
    passed = bool(p["lo"] > 0 and p["sharpe"] >= 1.5 and all(v > 0 for v in p["years"].values()))
    print("\nVERDICT (pairs, dev):", "PASS" if passed else "FAIL")
    res["pass"] = passed
    (OUT_DIR / "pairs.json").write_text(json.dumps(res, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
