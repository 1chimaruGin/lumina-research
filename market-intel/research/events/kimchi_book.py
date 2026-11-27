#!/usr/bin/env python3
"""§4.53 Kimchi premium (level), low-turnover books with funding. Kill criteria: RESEARCH.md §4.53."""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1] / "portfolio"))
import json
import numpy as np
import pandas as pd
from intraday_reversal import stats
from vss.config import OUT_DIR

DAY = 86_400_000
COST = 0.0010
DEV0, DEV1 = "2025-03", "2026-10"


def main() -> int:
    M = pd.read_parquet(OUT_DIR / "kimchi_panel.parquet")
    F = pd.read_parquet(OUT_DIR / "funding_bin.parquet"); F["day"] = F.ts // DAY
    fd = F.groupby(["symbol", "day"]).rate.sum()
    M["fund_next"] = [fd.get((s, d + 1), np.nan) for s, d in zip(M.symbol, M.day)]
    M["pct"] = M.groupby("day").prem.rank(pct=True)
    days = sorted(M.day.unique())
    books = {}
    # (a) hysteresis
    L, S, prev, rows = set(), set(), {}, []
    for d in days:
        x = M[M.day == d].set_index("symbol")
        if len(x) < 10:
            continue
        L = {s for s in L if s in x.index and x.pct[s] <= 0.4} | set(x.index[x.pct <= 0.2])
        S = {s for s in S if s in x.index and x.pct[s] >= 0.6} | set(x.index[x.pct >= 0.8])
        w = {**{s: 1/len(L) for s in L}, **{s: -1/len(S) for s in S}}
        turn = sum(abs(w.get(a, 0) - prev.get(a, 0)) for a in set(w) | set(prev)); prev = w
        g = sum(w[s]*x.y1[s] for s in w); fu = -sum(w[s]*x.fund_next[s] for s in w if np.isfinite(x.fund_next[s]))
        rows.append({"day": d, "gross": g, "net": g - COST*turn, "net_f": g - COST*turn + fu, "turn": turn})
    books["hysteresis"] = pd.DataFrame(rows).set_index("day")
    # (b, c) overlapping H-day books
    for H in (3, 5):
        hist, prevW, rows = [], {}, []
        for d in days:
            x = M[M.day == d].set_index("symbol")
            if len(x) < 10:
                continue
            n = max(1, int(len(x)*0.2)); xs = x.sort_values("prem")
            w = {**{s: 1/n for s in xs.index[:n]}, **{s: -1/n for s in xs.index[-n:]}}
            hist = (hist + [w])[-H:]
            W = {}
            for h in hist:
                for s, v in h.items():
                    W[s] = W.get(s, 0) + v/H
            W = {s: v for s, v in W.items() if s in x.index}
            turn = sum(abs(W.get(a, 0) - prevW.get(a, 0)) for a in set(W) | set(prevW)); prevW = W
            g = sum(v*x.y1[s] for s, v in W.items()); fu = -sum(v*x.fund_next[s] for s, v in W.items() if np.isfinite(x.fund_next[s]))
            rows.append({"day": d, "gross": g, "net": g - COST*turn, "net_f": g - COST*turn + fu, "turn": turn})
        books[f"hold{H}"] = pd.DataFrame(rows).set_index("day")
    res = {}
    for name, B in books.items():
        B["month"] = pd.to_datetime(B.index*DAY, unit="ms").strftime("%Y-%m")
        print(f"\n=== {name}: average daily turnover {B.turn.mean():.2f}x ===")
        for per, msk in (("DEV", (B.month >= DEV0) & (B.month < DEV1)), ("PRE", B.month < DEV0), ("OCT-NOV", B.month >= DEV1)):
            if msk.sum() < 10:
                continue
            res[f"{name}_{per}"] = stats(B[msk], "net", f"{per} net")
            stats(B[msk], "gross", f"{per} gross")
            Bf = B[msk & (pd.to_datetime(B.index*DAY, unit="ms") <= "2026-10-31")]
            if len(Bf) >= 10:
                res[f"{name}_{per}_fund"] = stats(Bf, "net_f", f"{per} net incl. funding")
    p = res["hysteresis_DEV"]
    passed = bool(p["lo"] > 0 and p["sharpe"] >= 1.5 and all(v > 0 for v in p["years"].values())
                  and res["hysteresis_PRE"]["mean"] > 0 and res["hysteresis_OCT-NOV"]["mean"] > 0)
    print("\nVERDICT (hysteresis book, dev + pre + Oct-Nov):", "PASS (-> forward paper test)" if passed else "FAIL")
    res["pass"] = passed
    (OUT_DIR / "kimchi_book.json").write_text(json.dumps(res, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
