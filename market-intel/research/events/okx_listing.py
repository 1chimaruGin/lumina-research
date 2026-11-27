#!/usr/bin/env python3
"""§4.61 OKX spot-listing announcements on Binance perps: latency curve on aggTrades. Kill criteria: RESEARCH.md §4.61."""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))
import json, os, re
import numpy as np
import pandas as pd
from announcements import boot
from upbit import agg
from vss.config import DATA_DIR, OUT_DIR

SLIP, FEE = 0.0020, 0.0005
LAT = (1, 3, 5, 10, 30, 60)
EXITS = (("5m", 300), ("30m", 1800), ("4h", 14400))
DEV0, DEV1 = "2025-03", "2026-10"
DAY = 86_400_000


def ticker(title):
    m = re.search(r"OKX (?:to list|will list|will launch|to launch)\s+([A-Z0-9]{2,12})(?:\s|/|\()", title)
    return m.group(1) if m else None


def main() -> int:
    A = pd.read_parquet(DATA_DIR / "news/announcements.parquet")
    A = A[(A.venue == "okx") & (A.catalog == "announcements-new-listings") & (A.published_ts >= 1722470400000)
          & A.title.str.contains("spot trading", case=False) & ~A.title.str.contains("Tokenized|margin|pre-market|postpone", case=False)]
    perps = {p.split("-1m")[0] for p in os.listdir(DATA_DIR / "klines/um") if p.endswith("-1m.parquet")}
    ev = []
    for r in A.itertuples():
        tk = ticker(r.title)
        if tk:
            for sym in (f"{tk}USDT", f"1000{tk}USDT"):
                if sym in perps:
                    ev.append({"symbol": sym, "pub": int(r.published_ts), "title": r.title}); break
    E = pd.DataFrame(ev).drop_duplicates(["symbol", "pub"])
    print(f"{len(A)} OKX spot-listing notices; {len(E)} with a trading Binance perp", flush=True)
    rows = []
    for r in E.itertuples():
        ds0 = pd.to_datetime(r.pub, unit="ms").strftime("%Y-%m-%d"); ds1 = (pd.to_datetime(r.pub, unit="ms") + pd.Timedelta(days=1)).strftime("%Y-%m-%d")
        parts = [x for x in (agg(r.symbol, ds0), agg(r.symbol, ds1)) if x is not None]
        if not parts:
            continue
        x = pd.concat(parts).sort_values("transact_time", kind="stable"); t = x.transact_time.to_numpy(np.int64); p = x.price.to_numpy(float)
        i = np.searchsorted(t, r.pub)
        if i == 0 or i >= len(t) or t[-1] < r.pub + 4*3600_000 + 120_000:
            continue
        p0 = p[i-1]; mv = p[i:]/p0 - 1; j = np.flatnonzero(mv >= 0.02)
        rec = {"symbol": r.symbol, "pub": r.pub, "title": r.title, "lag2pct": float((t[i + j[0]] - r.pub)/1000) if len(j) else np.nan}
        for L in LAT:
            k = np.searchsorted(t, r.pub + L*1000)
            rec[f"move_{L}s"] = p[k]/p0 - 1
            for name, h in EXITS:
                m = np.searchsorted(t, t[k] + h*1000)
                if m < len(t):
                    rec[f"L{L}_{name}"] = p[m]*(1 - SLIP)/(p[k]*(1 + SLIP)) - 1 - 2*FEE
        rows.append(rec)
    X = pd.DataFrame(rows)
    X["month"] = pd.to_datetime(X.pub, unit="ms").dt.strftime("%Y-%m"); X["day"] = X.pub // DAY
    X.to_parquet(OUT_DIR / "okx_listing.parquet", index=False)
    lag = X.lag2pct.dropna()
    print(f"{len(X)} events with trade data; first >= 2% trade {lag.median():+.1f} s after published_ts (p10 {lag.quantile(.1):+.1f}, p90 {lag.quantile(.9):+.1f}); "
          f"{X.lag2pct.isna().mean()*100:.0f}% never rose 2%")
    print("move from the pre-publication price: " + "  ".join(f"{L}s {X[f'move_{L}s'].mean()*100:+.2f}%" for L in LAT))
    res = {}
    for per, msk in (("DEV", (X.month >= DEV0) & (X.month < DEV1)), ("OTHER", (X.month < DEV0) | (X.month >= DEV1))):
        D = X[msk]; print(f"\n=== {per}: {len(D)} events ===")
        for L in LAT:
            cells = []
            for name, _ in EXITS:
                c = f"L{L}_{name}"; x = D[c].dropna()
                if len(x) < 5:
                    continue
                lo, hi = boot(x.to_numpy(), D.loc[x.index, "day"].to_numpy()); ys = x.groupby(D.loc[x.index, "month"].str[:4]).mean()
                res[f"{per}_{c}"] = {"n": len(x), "mean": float(x.mean()), "lo": float(lo), "hi": float(hi), "years": ys.to_dict()}
                cells.append(f"{name} {x.mean()*100:+.2f}% [{lo*100:+.2f},{hi*100:+.2f}]")
            print(f"  latency {L:>2}s: " + "  ".join(cells), flush=True)
    p = res.get("DEV_L5_30m", {"n": 0}); q = res.get("DEV_L10_30m", {"mean": -1})
    passed = bool(p["n"] >= 20 and p["lo"] > 0 and all(v > 0 for v in p["years"].values()) and q["mean"] > 0)
    print("\nVERDICT (OKX spot listings, 5 s, 30 min, dev):", "PASS" if passed else "FAIL")
    res["pass"] = passed
    (OUT_DIR / "okx_listing.json").write_text(json.dumps(res, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
