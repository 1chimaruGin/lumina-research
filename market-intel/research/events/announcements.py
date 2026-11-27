#!/usr/bin/env python3
"""
§4.44 Binance announcement event study: listings/airdrops long, delistings/monitoring tag short, entered >= 60 s after
publication. Kill criteria: RESEARCH.md §4.44.

    python research/events/announcements.py
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))

import json, os, re

import numpy as np
import pandas as pd

from vss import klines
from vss.config import DATA_DIR, OUT_DIR

MIN, DAY = 60_000, 86_400_000
COST = 0.0018
DEV0, DEV1 = "2025-03", "2026-10"
H = {"r30": 30, "r4h": 240, "r24h": 1440}


def boot(x, blk, n=2000, seed=0):
    rng = np.random.default_rng(seed); u, inv = np.unique(blk, return_inverse=True)
    s = np.bincount(inv, x, len(u)); c = np.bincount(inv, None, len(u)); v = []
    for _ in range(n):
        k = rng.integers(0, len(u), len(u)); v.append(s[k].sum()/c[k].sum())
    return np.percentile(v, [2.5, 97.5])


def classify(title):
    t = title.lower()
    if "monitoring tag" in t and ("include" in t or "extend" in t or "add" in t or "apply" in t):
        return "monitoring", -1
    if "will delist" in t and "margin" not in t:
        return "delisting", -1
    if "hodler airdrop" in t:
        return "airdrop", 1
    if ("will list" in t or re.match(r"^binance lists", t)) and "futures" not in t and "perpetual" not in t:
        return "listing", 1
    return None, 0


def tickers(row, kind):
    if row.coin:
        return [row.coin]
    t = row.title
    if kind in ("delisting",):
        m = re.search(r"[Dd]elist (.+?) on \d{4}", t)
        if m:
            return [x.strip() for x in re.split(r",|and", m.group(1)) if re.fullmatch(r"[A-Z0-9]{2,12}", x.strip())]
    if kind == "monitoring":
        m = re.search(r"[Ii]nclude (.+?)$", t) or re.search(r"[Tt]ag (?:to|on) (.+?)$", t)
        if m:
            return [x.strip() for x in re.split(r",|and", m.group(1)) if re.fullmatch(r"[A-Z0-9]{2,12}", x.strip())]
    return re.findall(r"\(([A-Z0-9]{2,12})\)", t)


def main() -> int:
    A = pd.read_parquet(DATA_DIR / "news/announcements.parquet")
    A = A[(A.venue == "binance") & (A.published_ts >= 1722470400000)].copy()
    perps = {p.split("-1m")[0] for p in os.listdir(DATA_DIR / "klines/um") if p.endswith("-1m.parquet")}
    ev = []
    for r in A.itertuples():
        kind, side = classify(r.title)
        if not kind:
            continue
        for tk in tickers(r, kind):
            for sym in (f"{tk}USDT", f"1000{tk}USDT"):
                if sym in perps:
                    ev.append({"symbol": sym, "kind": kind, "side": side, "pub": int(r.published_ts), "title": r.title}); break
    E = pd.DataFrame(ev).drop_duplicates(["symbol", "kind", "pub"])
    print(f"{len(E)} candidate events with a Binance perp: " + E.kind.value_counts().to_dict().__repr__(), flush=True)
    rows = []
    for sym, g in E.groupby("symbol"):
        d = klines.load("um", sym)
        if d is None or d.empty:
            continue
        t = d.ts.to_numpy(); o = d.open.to_numpy(float)
        for r in g.itertuples():
            m0 = (r.pub // MIN)*MIN
            ent = m0 + MIN if r.pub - m0 <= 0 else m0 + 2*MIN       # first minute starting >= 60 s after publication
            if (ent - r.pub) < 60_000:
                ent += MIN
            i0, ie = np.searchsorted(t, m0), np.searchsorted(t, ent)
            if ie + 1441 >= len(t) or t[i0] != m0 or t[ie] != ent or t[ie+1440] - t[ie] != 1440*MIN:
                continue
            rec = {"symbol": sym, "kind": r.kind, "side": r.side, "pub": r.pub, "title": r.title,
                   "missed": r.side*(o[ie]/o[i0] - 1)}
            for k, h in H.items():
                rec[k] = r.side*(o[ie+h]/o[ie] - 1) - COST
            rows.append(rec)
    X = pd.DataFrame(rows)
    X["month"] = pd.to_datetime(X.pub, unit="ms").dt.strftime("%Y-%m"); X["day"] = X.pub // DAY
    X.to_parquet(OUT_DIR / "announcement_events.parquet", index=False)
    res = {}
    def rep(D, col, lab):
        x = D[col].to_numpy()
        if len(x) < 5:
            print(f"  {lab:<40} n {len(x)}"); return {"n": len(x)}
        lo, hi = boot(x, D.day.to_numpy()); ys = D.groupby(D.month.str[:4])[col].mean()
        print(f"  {lab:<40} n {len(x):>4}  mean {x.mean()*100:+.2f}% [{lo*100:+.2f},{hi*100:+.2f}]  median {np.median(x)*100:+.2f}%  win {np.mean(x > 0)*100:.0f}%  "
              + " ".join(f"{a} {b*100:+.2f}%" for a, b in ys.items()), flush=True)
        return {"n": len(x), "mean": float(x.mean()), "lo": float(lo), "hi": float(hi), "years": ys.to_dict()}
    for name, msk in (("DEV", (X.month >= DEV0) & (X.month < DEV1)), ("PRE 2024-08 -> 2025-02", X.month < DEV0), ("OCT 2026", X.month >= DEV1)):
        D = X[msk]
        print(f"\n=== {name}: {len(D)} events ===")
        if not len(D):
            continue
        res[f"{name[:3]}_missed"] = rep(D, "missed", "move bots took (pub minute -> entry)")
        for k in H:
            res[f"{name[:3]}_{k}"] = rep(D, k, f"ALL pooled, exit {k[1:]}")
        for kind in ("listing", "airdrop", "delisting", "monitoring"):
            Dk = D[D.kind == kind]
            if len(Dk):
                res[f"{name[:3]}_{kind}_r4h"] = rep(Dk, "r4h", f"  {kind} ({'long' if Dk.side.iloc[0] > 0 else 'short'}), +4h")
                rep(Dk, "missed", f"  {kind}: move before entry")
    p = res.get("DEV_r4h", {"n": 0})
    passed = bool(p["n"] >= 30 and p["lo"] > 0 and all(v > 0 for v in p["years"].values()))
    print("\nVERDICT (pooled +4 h, dev):", "PASS" if passed else "FAIL")
    res["pass"] = passed
    (OUT_DIR / "announcement_events.json").write_text(json.dumps(res, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
