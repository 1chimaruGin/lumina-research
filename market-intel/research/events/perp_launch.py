#!/usr/bin/env python3
"""§4.49 Binance perp-launch announcements, long Binance spot >= 60 s after publication. Kill criteria: RESEARCH.md §4.49."""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))
import json, os, re
import numpy as np
import pandas as pd
from announcements import boot
from vss import klines
from vss.config import DATA_DIR, OUT_DIR

MIN, DAY = 60_000, 86_400_000
COST = 0.0020
DEV0, DEV1 = "2025-03", "2026-10"
H = {"r30m": 30, "r4h": 240, "r24h": 1440, "r72h": 4320}


def main() -> int:
    A = pd.read_parquet(DATA_DIR / "news/announcements.parquet")
    A = A[(A.venue == "binance") & (A.published_ts >= 1722470400000) & A.title.str.contains("Will Launch USD") & ~A.title.str.contains("Postpone|Delay", case=False)]
    spot = {p.split("-1m")[0] for p in os.listdir(DATA_DIR / "klines/spot") if p.endswith("-1m.parquet")}
    ev = []
    for r in A.itertuples():
        for tk in set(re.findall(r"\b(?:1000)?([A-Z0-9]{2,15})USDT\b", r.title)):
            if f"{tk}USDT" in spot:
                ev.append({"symbol": f"{tk}USDT", "pub": int(r.published_ts), "title": r.title})
    E = pd.DataFrame(ev).drop_duplicates(["symbol", "pub"])
    print(f"{len(A)} perp-launch announcements; {len(E)} coin events with Binance spot", flush=True)
    rows = []
    for sym, g in E.groupby("symbol"):
        d = klines.load("spot", sym)
        if d is None or d.empty:
            continue
        t = d.ts.to_numpy(); o = d.open.to_numpy(float)
        for r in g.itertuples():
            m0 = (r.pub // MIN)*MIN; ent = m0 + MIN
            while ent - r.pub < 60_000:
                ent += MIN
            i0, ie = np.searchsorted(t, m0), np.searchsorted(t, ent)
            if ie + 4321 >= len(t) or t[i0] != m0 or t[ie] != ent or t[ie+4320] - t[ie] > 4400*MIN:
                continue
            rec = {"symbol": sym, "pub": r.pub, "first1m": o[ie]/o[i0] - 1}
            for k, h in H.items():
                rec[k] = o[ie+h]/o[ie] - 1 - COST
                rec[k + "_short"] = -(o[ie+h]/o[ie] - 1) - COST
            rows.append(rec)
    X = pd.DataFrame(rows)
    X["month"] = pd.to_datetime(X.pub, unit="ms").dt.strftime("%Y-%m"); X["day"] = X.pub // DAY
    X.to_parquet(OUT_DIR / "perp_launch_events.parquet", index=False)
    res = {}
    for name, msk in (("DEV", (X.month >= DEV0) & (X.month < DEV1)), ("PRE 2024-08 -> 2025-02", X.month < DEV0)):
        D = X[msk]; print(f"\n=== {name}: {len(D)} events ===")
        for c in ["first1m"] + list(H) + [k + "_short" for k in H]:
            x = D[c].to_numpy(); lo, hi = boot(x, D.day.to_numpy()); ys = D.groupby(D.month.str[:4])[c].mean()
            res[f"{name[:3]}_{c}"] = {"n": len(x), "mean": float(x.mean()), "lo": float(lo), "hi": float(hi), "years": ys.to_dict()}
            print(f"  {c:<12} n {len(x):>4}  mean {x.mean()*100:+.2f}% [{lo*100:+.2f},{hi*100:+.2f}]  median {np.median(x)*100:+.2f}%  win {np.mean(x > 0)*100:.0f}%  "
                  + " ".join(f"{a} {b*100:+.2f}%" for a, b in ys.items()), flush=True)
    p = res["DEV_r4h"]
    passed = bool(p["n"] >= 30 and p["lo"] > 0 and all(v > 0 for v in p["years"].values()))
    print("\nVERDICT (long spot +4 h, dev):", "PASS" if passed else "FAIL")
    res["pass"] = passed
    (OUT_DIR / "perp_launch.json").write_text(json.dumps(res, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
