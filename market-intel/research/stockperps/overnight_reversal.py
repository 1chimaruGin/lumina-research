#!/usr/bin/env python3
"""§4.65 Hyperliquid xyz stock perps: closed-market move vs reversal after the US open. Kill criteria: RESEARCH.md §4.65."""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
import json, time, urllib.request
import numpy as np
import pandas as pd
from scipy.stats import spearmanr
from vss.config import OUT_DIR

HR, DAY = 3_600_000, 86_400_000
COST = 2*(0.0010 + 0.0010)
NON_STOCK = {"XYZ100", "GOLD", "SILVER", "CL", "COPPER", "NATGAS", "URANIUM", "ALUMINIUM", "PLATINUM", "PALLADIUM", "DXY", "JPY", "EUR",
             "KR200", "JP225", "SMSN", "SKHX", "SOFTBANK", "HYUNDAI", "KIOXIA", "VIX", "SP500", "CORN", "WHEAT", "TTF", "BRENTOIL"}
CACHE = OUT_DIR / "stockperps"; CACHE.mkdir(exist_ok=True)
SPLIT = pd.Timestamp("2026-08-01", tz="UTC").value // 10**6


def post(body):
    for a in range(6):
        try:
            req = urllib.request.Request("https://api.hyperliquid.xyz/info", data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
            return json.loads(urllib.request.urlopen(req, timeout=30).read())
        except Exception:
            time.sleep(5*(a + 1))
    raise RuntimeError("hyperliquid unreachable")


def hl_hourly(coin):
    f = CACHE / f"hl_{coin.replace(':', '_')}.parquet"
    if f.exists():
        return pd.read_parquet(f)
    x = post({"type": "candleSnapshot", "req": {"coin": coin, "interval": "1h", "startTime": 1767225600000, "endTime": int(time.time()*1000)}}); time.sleep(1.0)
    d = pd.DataFrame({"t": [r["t"] for r in x], "o": [float(r["o"]) for r in x], "c": [float(r["c"]) for r in x]})
    d.to_parquet(f, index=False); return d


def yahoo(tk):
    f = CACHE / f"yh_{tk}.parquet"
    if f.exists():
        return pd.read_parquet(f)
    u = f"https://query1.finance.yahoo.com/v8/finance/chart/{tk}?interval=60m&range=730d"
    try:
        d = json.loads(urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"}), timeout=30).read())["chart"]["result"][0]
    except Exception:
        pd.DataFrame(columns=["t", "o", "c"]).to_parquet(f, index=False); return pd.read_parquet(f)
    time.sleep(1.0)
    if d["meta"].get("exchangeTimezoneName") != "America/New_York" or "timestamp" not in d:
        pd.DataFrame(columns=["t", "o", "c"]).to_parquet(f, index=False); return pd.read_parquet(f)
    q = d["indicators"]["quote"][0]
    y = pd.DataFrame({"t": np.array(d["timestamp"], dtype="int64")*1000, "o": q["open"], "c": q["close"]}).dropna()
    y.to_parquet(f, index=False); return y


def main() -> int:
    names = [u["name"] for u in post({"type": "meta", "dex": "xyz"})["universe"]]
    rows, used = [], []
    for coin in names:
        tk = coin.split(":")[1]
        if tk in NON_STOCK:
            continue
        P = hl_hourly(coin)
        if len(P) < 1000:
            continue
        Y = yahoo(tk)
        if len(Y) < 200:
            continue
        pt, po, pc = P.t.to_numpy(), P.o.to_numpy(), P.c.to_numpy()
        Y["d"] = Y.t // DAY
        sess = Y.groupby("d").agg(first_t=("t", "min"), first_o=("o", "first"), last_t=("t", "max"), last_c=("c", "last"))
        sess = sess[(sess.first_t >= pt[0]) & (sess.first_t <= pt[-1])]
        # same instrument check: median perp / stock price ratio near 1
        ratio = []
        for r in sess.itertuples():
            i = np.searchsorted(pt, (r.first_t // HR + 1)*HR)
            if i < len(pt):
                ratio.append(po[i]/r.first_o)
        if not ratio or not (0.9 < np.median(ratio) < 1.1):
            continue
        used.append(tk)
        S = sess.reset_index()
        for k in range(1, len(S)):
            prev, cur = S.iloc[k-1], S.iloc[k]
            close_t = prev.last_t + HR                                  # the stock's session close (last 60-min bar start + 1 h)
            ic = np.searchsorted(pt, (close_t // HR)*HR - HR)           # perp bar ending at (or just before) the close
            ib = np.searchsorted(pt, cur.first_t // HR*HR) - 1          # last full perp hour before the open hour
            ie = np.searchsorted(pt, (cur.first_t // HR + 1)*HR)        # first perp hour starting after the open (causal entry)
            if ic >= len(pt) or ib < 0 or ie + 3 >= len(pt) or pt[ie] != (cur.first_t // HR + 1)*HR or ib <= ic:
                continue
            p_close, p_before = pc[ic], pc[ib]
            M = p_before/p_close - 1
            gap = cur.first_o/prev.last_c - 1
            r1 = pc[ie]/po[ie] - 1; r3 = pc[ie + 2]/po[ie] - 1
            iend = np.searchsorted(pt, cur.last_t // HR*HR); rS = pc[min(iend, len(pc) - 1)]/po[ie] - 1
            rows.append({"tk": tk, "t": int(cur.first_t), "day": int(cur.first_t // DAY), "M": M, "gap": gap, "r1": r1, "r3": r3, "rS": rS,
                         "weekend": int(cur.first_t - prev.last_t > 2*DAY)})
    X = pd.DataFrame(rows).dropna()
    X.to_parquet(OUT_DIR / "stockperp_overnight.parquet", index=False)
    print(f"{len(used)} stock perps matched to US tickers: {', '.join(used)}")
    print(f"{len(X):,} session opens; Spearman(M, stock overnight gap) {spearmanr(X.M, X.gap).correlation:+.3f}; "
          f"Spearman(M, perp first hour after open) {spearmanr(X.M, X.r1).correlation:+.3f}; (M, rest of session) {spearmanr(X.M, X.rS).correlation:+.3f}")
    res = {}
    rng = np.random.default_rng(0)
    for thr in (0.02, 0.01, 0.04):
        E = X[X.M.abs() >= thr]
        for col, lab in (("r1", "1 h"), ("r3", "3 h"), ("rS", "to close")):
            x = (-np.sign(E.M)*E[col] - COST).to_numpy()
            if len(x) < 10:
                continue
            u, inv = np.unique(E.day.to_numpy(), return_inverse=True); sm = np.bincount(inv, x, len(u)); cn = np.bincount(inv, None, len(u))
            bs = [sm[k].sum()/cn[k].sum() for k in (rng.integers(0, len(u), len(u)) for _ in range(2000))]
            lo, hi = np.percentile(bs, [2.5, 97.5])
            h1, h2 = x[(E.t < SPLIT).to_numpy()].mean(), x[(E.t >= SPLIT).to_numpy()].mean()
            res[f"t{thr}_{col}"] = {"n": len(x), "mean": float(x.mean()), "lo": float(lo), "hi": float(hi), "h1": float(h1), "h2": float(h2)}
            print(f"  |M| >= {thr*100:.0f}%  fade, exit {lab:<8} n {len(x):>4}  mean {x.mean()*100:+.2f}% [{lo*100:+.2f},{hi*100:+.2f}]  win {np.mean(x > 0)*100:.0f}%  "
                  f"Apr-Jul {h1*100:+.2f}%  Aug-Nov {h2*100:+.2f}%", flush=True)
    p = res.get("t0.02_r1", {"n": 0})
    passed = bool(p["n"] >= 50 and p["lo"] > 0 and p["h1"] > 0 and p["h2"] > 0)
    print("\nVERDICT (fade |M| >= 2%, exit 1 h):", "PASS (-> forward paper test)" if passed else "FAIL")
    res["pass"] = passed
    (OUT_DIR / "stockperp_overnight.json").write_text(json.dumps(res, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
