#!/usr/bin/env python3
"""
§4.46 Upbit trade notices on Binance perps: fetch notices, build events, minute-bar study, fetch aggTrades, latency curve.
Kill criteria: RESEARCH.md §4.46.   python research/events/upbit.py
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))

import io, json, os, re, time, urllib.request, zipfile

import numpy as np
import pandas as pd

from announcements import boot
from vss import klines
from vss.config import DATA_DIR, OUT_DIR

MIN, DAY = 60_000, 86_400_000
SLIP, FEE = 0.0020, 0.0005
LAT = (1, 3, 5, 10, 30, 60)
DEV0, DEV1 = "2025-03", "2026-10"
UA = {"User-Agent": "Mozilla/5.0"}


def notices() -> pd.DataFrame:
    f = OUT_DIR / "upbit_notices.parquet"
    if f.exists():
        return pd.read_parquet(f)
    cache = OUT_DIR / "upbit_pages"; cache.mkdir(exist_ok=True)
    out, page = [], 1
    while True:
        cf = cache / f"{page}.json"
        if cf.exists():
            d = json.loads(cf.read_text())
        else:
            u = f"https://api-manager.upbit.com/api/v1/announcements?os=web&page={page}&per_page=20&category=trade"
            for a in range(8):
                try:
                    d = json.loads(urllib.request.urlopen(urllib.request.Request(u, headers=UA), timeout=20).read())["data"]; break
                except Exception:
                    time.sleep(30*(a + 1))
            cf.write_text(json.dumps(d)); time.sleep(6.0)
        out += d["notices"]
        if page >= d["total_pages"]:
            break
        page += 1
    N = pd.DataFrame(out)
    N["ts"] = pd.to_datetime(N.first_listed_at).astype("int64") // 10**6
    N.to_parquet(f, index=False)
    return N


def classify(t):
    if "신규 거래지원" in t:
        return "listing", 1
    if "거래지원 종료" in t:
        return "delisting", -1
    if "유의 종목 지정" in t or "유의종목 지정" in t:
        return "warning", -1
    return None, 0


def agg(sym, ds):
    for f in (DATA_DIR / "aggtrades/um" / sym / f"{ds}.parquet", OUT_DIR / "ann_aggtrades" / sym / f"{ds}.parquet"):
        if f.exists():
            return pd.read_parquet(f, columns=["price", "transact_time"])
    url = f"https://data.binance.vision/data/futures/um/daily/aggTrades/{sym}/{sym}-aggTrades-{ds}.zip"
    try:
        raw = urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "research-client"}), timeout=120).read()
    except Exception:
        return None
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        with z.open(z.namelist()[0]) as fh:
            d = pd.read_csv(fh, header=None)
    if str(d.iloc[0, 0]).startswith("agg"):
        d = d.iloc[1:]
    d = d.iloc[:, [1, 5, 6]]; d.columns = ["price", "transact_time", "is_buyer_maker"]
    d["price"] = d.price.astype(float); d["transact_time"] = d.transact_time.astype("int64")
    f = OUT_DIR / "ann_aggtrades" / sym / f"{ds}.parquet"; f.parent.mkdir(parents=True, exist_ok=True)
    d[["price", "transact_time"]].to_parquet(f, index=False); time.sleep(0.3)
    return d[["price", "transact_time"]]


def main() -> int:
    N = notices()
    perps = {p.split("-1m")[0] for p in os.listdir(DATA_DIR / "klines/um") if p.endswith("-1m.parquet")}
    ev = []
    for r in N.itertuples():
        kind, side = classify(r.title)
        if not kind or r.ts < 1722470400000:
            continue
        for tk in re.findall(r"\(([A-Z0-9]{2,12})\)", r.title):
            for sym in (f"{tk}USDT", f"1000{tk}USDT"):
                if sym in perps:
                    ev.append({"symbol": sym, "kind": kind, "side": side, "pub": int(r.ts), "title": r.title}); break
    E = pd.DataFrame(ev).drop_duplicates(["symbol", "kind", "pub"])
    print(f"{len(N)} notices; {len(E)} events with a Binance perp: {E.kind.value_counts().to_dict()}", flush=True)
    rows = []
    for r in E.itertuples():
        d = klines.load("um", r.symbol)
        t = d.ts.to_numpy(); o = d.open.to_numpy(float)
        m0 = (r.pub // MIN)*MIN; ent = m0 + MIN
        while ent - r.pub < 60_000:
            ent += MIN
        i0, ie = np.searchsorted(t, m0), np.searchsorted(t, ent)
        if ie + 1441 >= len(t) or t[i0] != m0 or t[ie] != ent or t[ie+1440] - t[ie] != 1440*MIN:
            continue
        rec = {"symbol": r.symbol, "kind": r.kind, "side": r.side, "pub": r.pub, "title": r.title,
               "missed_1m": r.side*(o[ie]/o[i0] - 1), "m30": r.side*(o[ie+30]/o[ie] - 1) - 0.0018,
               "m4h": r.side*(o[ie+240]/o[ie] - 1) - 0.0018, "m24h": r.side*(o[ie+1440]/o[ie] - 1) - 0.0018}
        ds0 = pd.to_datetime(r.pub, unit="ms").strftime("%Y-%m-%d"); ds1 = (pd.to_datetime(r.pub, unit="ms") + pd.Timedelta(days=1)).strftime("%Y-%m-%d")
        parts = [x for x in (agg(r.symbol, ds0), agg(r.symbol, ds1)) if x is not None]
        if parts:
            x = pd.concat(parts).sort_values("transact_time", kind="stable"); tt = x.transact_time.to_numpy(np.int64); p = x.price.to_numpy(float)
            i = np.searchsorted(tt, r.pub)
            if 0 < i < len(tt) and tt[-1] >= r.pub + 4*3600_000 + 120_000:
                p0 = p[i-1]; mv = r.side*(p[i:]/p0 - 1); j = np.flatnonzero(mv >= 0.02)
                rec["lag2pct"] = float((tt[i + j[0]] - r.pub)/1000) if len(j) else np.nan
                for L in LAT:
                    k = np.searchsorted(tt, r.pub + L*1000)
                    rec[f"move_{L}s"] = r.side*(p[k]/p0 - 1)
                    for name, h in (("5m", 300), ("30m", 1800), ("4h", 14400)):
                        m = np.searchsorted(tt, tt[k] + h*1000)
                        if m < len(tt):
                            rec[f"L{L}_{name}"] = r.side*(p[m]*(1 - r.side*SLIP)/(p[k]*(1 + r.side*SLIP)) - 1) - 2*FEE
        rows.append(rec)
    X = pd.DataFrame(rows)
    X["month"] = pd.to_datetime(X.pub, unit="ms").dt.strftime("%Y-%m"); X["day"] = X.pub // DAY
    X.to_parquet(OUT_DIR / "upbit_events.parquet", index=False)
    res = {}
    def rep(D, c, lab):
        x = D[c].dropna()
        if len(x) < 5:
            print(f"  {lab:<44} n {len(x)}"); return {"n": len(x)}
        lo, hi = boot(x.to_numpy(), D.loc[x.index, "day"].to_numpy()); ys = x.groupby(D.loc[x.index, "month"].str[:4]).mean()
        print(f"  {lab:<44} n {len(x):>4}  mean {x.mean()*100:+.2f}% [{lo*100:+.2f},{hi*100:+.2f}]  median {x.median()*100:+.2f}%  win {np.mean(x > 0)*100:.0f}%  "
              + " ".join(f"{a} {b*100:+.2f}%" for a, b in ys.items()), flush=True)
        return {"n": len(x), "mean": float(x.mean()), "lo": float(lo), "hi": float(hi), "years": ys.to_dict()}
    lag = X.lag2pct.dropna() if "lag2pct" in X else pd.Series(dtype=float)
    if len(lag):
        print(f"timestamp check: first >= 2% trade {lag.median():+.1f} s after listed_at (p10 {lag.quantile(.1):+.1f}, p90 {lag.quantile(.9):+.1f}; {(lag < 0).mean()*100:.0f}% before)")
    for kind in ("listing", "delisting", "warning"):
        for name, msk in (("DEV", (X.month >= DEV0) & (X.month < DEV1)), ("OTHER (pre-dev + Oct-Nov 2026)", (X.month < DEV0) | (X.month >= DEV1))):
            D = X[(X.kind == kind) & msk]
            print(f"\n=== {kind} {name}: {len(D)} events ===")
            if not len(D):
                continue
            for c in ("missed_1m", "m30", "m4h", "m24h"):
                res[f"{kind}_{name[:3]}_{c}"] = rep(D, c, c)
            for L in LAT:
                if f"L{L}_30m" in D:
                    res[f"{kind}_{name[:3]}_L{L}_30m"] = rep(D, f"L{L}_30m", f"latency {L}s, exit 30 min (move by then {D[f'move_{L}s'].mean()*100:+.2f}%)")
    p = res.get("listing_DEV_L5_30m", {"n": 0})
    passed = bool(p["n"] >= 20 and p["lo"] > 0 and all(v > 0 for v in p["years"].values()))
    print("\nVERDICT (Upbit new listings, 5 s, exit 30 min, dev):", "PASS" if passed else "FAIL")
    res["pass"] = passed
    (OUT_DIR / "upbit_events.json").write_text(json.dumps(res, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
