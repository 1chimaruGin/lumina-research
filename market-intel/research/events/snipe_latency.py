#!/usr/bin/env python3
"""§4.45 Announcement sniping at seconds latency on aggTrades. Kill criteria: RESEARCH.md §4.45."""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))
import json
import numpy as np
import pandas as pd
from announcements import boot
from vss.config import DATA_DIR, OUT_DIR

SLIP, FEE = 0.0020, 0.0005
LAT = (1, 3, 5, 10, 30, 60)
EXITS = {"5m": 300, "30m": 1800, "4h": 14400}
DEV0, DEV1 = "2025-03", "2026-10"


def trades(sym, pub):
    out = []
    d0 = pd.to_datetime(pub, unit="ms").normalize()
    for d in (d0, d0 + pd.Timedelta(days=1)):
        ds = d.strftime("%Y-%m-%d")
        for f in (DATA_DIR / "aggtrades/um" / sym / f"{ds}.parquet", OUT_DIR / "ann_aggtrades" / sym / f"{ds}.parquet"):
            if f.exists():
                out.append(pd.read_parquet(f, columns=["price", "transact_time"])); break
    if not out:
        return None
    x = pd.concat(out).sort_values("transact_time", kind="stable")
    return x.transact_time.to_numpy(np.int64), x.price.to_numpy(float)


def main() -> int:
    X = pd.read_parquet(OUT_DIR / "announcement_events.parquet")
    rows = []
    for r in X.itertuples():
        tp = trades(r.symbol, r.pub)
        if tp is None:
            continue
        t, p = tp
        i = np.searchsorted(t, r.pub)
        if i == 0 or i >= len(t) or t[-1] < r.pub + 4*3600_000 + 120_000:
            continue
        p0 = p[i-1]
        mv = r.side*(p[i:]/p0 - 1)
        j = np.flatnonzero(mv >= 0.02)
        rec = {"symbol": r.symbol, "kind": r.kind, "side": r.side, "pub": r.pub, "month": r.month, "day": r.day,
               "lag2pct": float((t[i + j[0]] - r.pub)/1000) if len(j) else np.nan,
               "pre60": r.side*(p0/p[max(0, np.searchsorted(t, r.pub - 60_000) - 1)] - 1)}
        for L in LAT:
            k = np.searchsorted(t, r.pub + L*1000)
            if k >= len(t):
                continue
            ein = p[k]*(1 + r.side*SLIP)
            rec[f"move_{L}s"] = r.side*(p[k]/p0 - 1)
            for name, h in EXITS.items():
                m = np.searchsorted(t, t[k] + h*1000)
                if m < len(t):
                    eout = p[m]*(1 - r.side*SLIP)
                    rec[f"L{L}_{name}"] = r.side*(eout/ein - 1) - 2*FEE
        rows.append(rec)
    R = pd.DataFrame(rows)
    R.to_parquet(OUT_DIR / "snipe_latency_rows.parquet", index=False)
    D = R[(R.month >= DEV0) & (R.month < DEV1)]
    print(f"{len(R)} events with trade data ({len(D)} dev)")
    lag = R.lag2pct.dropna()
    print(f"timestamp check: first trade >= 2% in the announced direction came {lag.median():+.1f} s after published_ts (median; p10 {lag.quantile(.1):+.1f} s, p90 {lag.quantile(.9):+.1f} s; "
          f"{(lag < 0).mean()*100:.0f}% BEFORE publication; {R.lag2pct.isna().mean()*100:.0f}% never moved 2%); move in the 60 s before pub {R.pre60.mean()*100:+.2f}%")
    print("price move from the last pre-publication trade, by latency: " + "  ".join(f"{L}s {R[f'move_{L}s'].mean()*100:+.2f}%" for L in LAT))
    res = {}
    for L in LAT:
        for name in EXITS:
            c = f"L{L}_{name}"; x = D[c].dropna(); dd = D.loc[x.index, "day"].to_numpy()
            lo, hi = boot(x.to_numpy(), dd); ys = x.groupby(D.loc[x.index, "month"].str[:4]).mean()
            res[c] = {"n": len(x), "mean": float(x.mean()), "lo": float(lo), "hi": float(hi), "years": ys.to_dict()}
        print(f"  latency {L:>2}s (dev n {res[f'L{L}_30m']['n']}): " + "  ".join(
            f"exit {n} {res[f'L{L}_{n}']['mean']*100:+.2f}% [{res[f'L{L}_{n}']['lo']*100:+.2f},{res[f'L{L}_{n}']['hi']*100:+.2f}]" for n in EXITS)
              + "   years@30m " + " ".join(f"{a} {b*100:+.2f}%" for a, b in res[f"L{L}_30m"]["years"].items()), flush=True)
    print("\nby type (dev, 5 s, exit 30 m): " + "  ".join(f"{k} n{len(g)} {g['L5_30m'].mean()*100:+.2f}%" for k, g in D.groupby("kind")))
    p, q = res["L5_30m"], res["L10_30m"]
    passed = bool(p["n"] >= 30 and p["lo"] > 0 and all(v > 0 for v in p["years"].values()) and q["mean"] > 0)
    print("\nVERDICT (5 s latency, exit 30 min, dev):", "PASS" if passed else "FAIL")
    res["pass"] = passed
    (OUT_DIR / "snipe_latency.json").write_text(json.dumps(res, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
