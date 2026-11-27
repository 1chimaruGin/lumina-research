#!/usr/bin/env python3
"""§4.62 Binance perp-delisting notices: short >= 60 s after publication, exits +4 h / +24 h / +72 h (capped at delisting).
1-min klines from the data.binance.vision daily archive (delisted symbols). Kill criteria: RESEARCH.md §4.62."""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))
import io, json, re, time, urllib.request, zipfile
import numpy as np
import pandas as pd
from announcements import boot
from vss.config import DATA_DIR, OUT_DIR

MIN, DAY = 60_000, 86_400_000
COST = 0.0008 + 0.0030
DEV0, DEV1 = "2025-03", "2026-10"
CACHE = OUT_DIR / "delist_klines"; CACHE.mkdir(exist_ok=True)
H = {"r4h": 240, "r24h": 1440, "r72h": 4320}


def day_klines(sym, ds):
    f = CACHE / f"{sym}_{ds}.parquet"
    if f.exists():
        return pd.read_parquet(f)
    url = f"https://data.binance.vision/data/futures/um/daily/klines/{sym}/1m/{sym}-1m-{ds}.zip"
    try:
        raw = urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "research-client"}), timeout=60).read()
    except Exception:
        pd.DataFrame(columns=["ts", "open"]).to_parquet(f, index=False); return pd.read_parquet(f)
    with zipfile.ZipFile(io.BytesIO(raw)) as z, z.open(z.namelist()[0]) as fh:
        d = pd.read_csv(fh, header=None)
    if not str(d.iloc[0, 0]).isdigit():
        d = d.iloc[1:]
    d = pd.DataFrame({"ts": d.iloc[:, 0].astype("int64"), "open": d.iloc[:, 1].astype(float)})
    d.to_parquet(f, index=False); time.sleep(0.2)
    return d


def main() -> int:
    A = pd.read_parquet(DATA_DIR / "news/announcements.parquet")
    A = A[(A.venue == "binance") & (A.published_ts >= 1722470400000) & A.title.str.contains("Futures Will Delist", case=False)]
    ev = []
    for r in A.itertuples():
        t = r.title.split("COIN-M")[0]
        for s in set(re.findall(r"\b([A-Z0-9]{2,20}USDT)\b", t)):
            ev.append({"symbol": s, "pub": int(r.published_ts), "title": r.title})
    E = pd.DataFrame(ev).drop_duplicates(["symbol", "pub"])
    print(f"{len(A)} delisting notices, {len(E)} USDT perps named", flush=True)
    rows = []
    for r in E.itertuples():
        d0 = pd.to_datetime(r.pub, unit="ms").normalize()
        K = pd.concat([day_klines(r.symbol, (d0 + pd.Timedelta(days=k)).strftime("%Y-%m-%d")) for k in range(0, 4)]).sort_values("ts")
        if len(K) < 30:
            continue
        t, o = K.ts.to_numpy(np.int64), K.open.to_numpy(float)
        m0 = (r.pub // MIN)*MIN; ent = m0 + MIN
        while ent - r.pub < 60_000:
            ent += MIN
        i0, ie = np.searchsorted(t, m0), np.searchsorted(t, ent)
        if ie >= len(t) or i0 >= len(t) or t[ie] != ent or t[i0] != m0:
            continue
        rec = {"symbol": r.symbol, "pub": r.pub, "first1m": -(o[ie]/o[i0] - 1), "last_bar_h": (t[-1] - t[ie])/3600_000}
        for k, h in H.items():
            ix = min(np.searchsorted(t, t[ie] + h*MIN), len(t) - 1)
            rec[k] = -(o[ix]/o[ie] - 1) - COST
        rows.append(rec)
    X = pd.DataFrame(rows)
    X["month"] = pd.to_datetime(X.pub, unit="ms").dt.strftime("%Y-%m"); X["day"] = X.pub // DAY
    X.to_parquet(OUT_DIR / "perp_delist.parquet", index=False)
    print(f"{len(X)} events with archive bars; median bars available after entry {X.last_bar_h.median():.0f} h")
    res = {}
    for per, msk in (("DEV", (X.month >= DEV0) & (X.month < DEV1)), ("OTHER", (X.month < DEV0) | (X.month >= DEV1))):
        D = X[msk]; print(f"\n=== {per}: {len(D)} events ===")
        for c in ("first1m", "r4h", "r24h", "r72h"):
            x = D[c].to_numpy()
            if len(x) < 5:
                continue
            lo, hi = boot(x, D.day.to_numpy()); ys = D.groupby(D.month.str[:4])[c].mean()
            res[f"{per}_{c}"] = {"n": len(x), "mean": float(x.mean()), "lo": float(lo), "hi": float(hi), "years": ys.to_dict()}
            print(f"  {c:<8} n {len(x):>3}  mean {x.mean()*100:+.2f}% [{lo*100:+.2f},{hi*100:+.2f}]  median {np.median(x)*100:+.2f}%  win {np.mean(x > 0)*100:.0f}%  "
                  + " ".join(f"{a} {b*100:+.2f}%" for a, b in ys.items()), flush=True)
    p = res.get("DEV_r24h", {"n": 0})
    passed = bool(p["n"] >= 20 and p["lo"] > 0 and all(v > 0 for v in p["years"].values()))
    print("\nVERDICT (short +1 min -> 24 h, dev):", "PASS" if passed else "FAIL")
    res["pass"] = passed
    (OUT_DIR / "perp_delist.json").write_text(json.dumps(res, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
