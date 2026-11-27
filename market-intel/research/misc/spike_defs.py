#!/usr/bin/env python3
"""
Different spike definitions produce different populations — never tested.

Every event in this repo comes from ONE rule (1m vol/SMA10 >= 50x AND
vol/prev >= 150x). That single choice fixes which 63,877 coin-days exist at all.
A looser or tighter definition is not a feature tweak, it is a different
universe, and the signal may simply live in a population this rule never
admits.
"""
import sys, itertools
from pathlib import Path
import numpy as np, pandas as pd
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from vss import klines
from vss.config import OUT_DIR

DEFS = [
    (10, 20, "loose      1m>=10 5m>=20"),
    (20, 50, "mid-loose  1m>=20 5m>=50"),
    (50, 150, "current    1m>=50 5m>=150"),
    (100, 300, "tight      1m>=100 5m>=300"),
    (200, 600, "very tight 1m>=200 5m>=600"),
]
BARRIER, DAYS, H = 0.30, 7, 7 * 1440

def events(sym, t1, t5, ma_n=10, min_qv=5000):
    d = klines.load("um", sym)
    if len(d) < 60000:
        return None
    v = d["volume"].astype(float); qv = d["quote_volume"].astype(float)
    prev = v.shift(1); ma = v.shift(1).rolling(ma_n, min_periods=ma_n).mean()
    hit = ((v / prev.where(prev > 0) >= t5) & (v / ma.where(ma > 0) >= t1)
           & (qv >= min_qv)).fillna(False)
    idx = np.flatnonzero(hit.to_numpy())
    if idx.size == 0:
        return None
    # one per day, the biggest
    dt = pd.to_datetime(d["ts"], unit="ms", utc=True).dt.floor("D").to_numpy()
    keep = {}
    r1 = (v / ma.where(ma > 0)).to_numpy()
    for i in idx:
        k = dt[i]
        if k not in keep or r1[i] > r1[keep[k]]:
            keep[k] = i
    idx = np.array(sorted(keep.values()))
    O = d["open"].to_numpy(); HI = d["high"].to_numpy(); LO = d["low"].to_numpy()
    n = len(d)
    out = []
    for i in idx:
        e = i + 1
        if e + H >= n:
            continue
        en = O[e]
        if not np.isfinite(en) or en <= 0:
            continue
        hi = HI[e:e+H]; lo = LO[e:e+H]
        up, dn = en*(1+BARRIER), en*(1-BARRIER)
        iu = np.argmax(hi >= up) if (hi >= up).any() else 10**9
        il = np.argmax(lo <= dn) if (lo <= dn).any() else 10**9
        out.append({"symbol": sym, "ts": int(d["ts"].iat[i]),
                    "ma_ratio": r1[i], "Y": 1.0 if iu < il else 0.0})
    return pd.DataFrame(out) if out else None

syms = klines.stored_symbols("um")
print(f"{len(syms)} symbols | +/-{BARRIER:.0%} / {DAYS}d\n")
print(f"{'definition':<26}{'events':>9}{'coins':>7}{'end-to-end':>12}")
rows = []
for t1, t5, lab in DEFS:
    parts = []
    for s in syms:
        e = events(s, t1, t5)
        if e is not None:
            parts.append(e)
    if not parts:
        print(f"{lab:<26}{'0':>9}"); continue
    df = pd.concat(parts, ignore_index=True)
    sc = df["Y"].mean() * 100
    rows.append({"definition": lab, "n": len(df), "coins": df.symbol.nunique(),
                 "end_to_end%": sc})
    print(f"{lab:<26}{len(df):>9,}{df.symbol.nunique():>7}{sc:>11.2f}%", flush=True)
    df.to_parquet(f"data/spikedef_{t1}_{t5}.parquet", index=False)
pd.DataFrame(rows).to_csv(OUT_DIR / "spike_defs.csv", index=False)
print(f"\n-> {OUT_DIR/'spike_defs.csv'}")
