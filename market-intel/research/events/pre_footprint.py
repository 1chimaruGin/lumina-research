#!/usr/bin/env python3
"""§4.59 Pre-announcement footprint before Binance listing/airdrop news vs matched controls. Kill criteria: RESEARCH.md §4.59."""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))
import json, os
import numpy as np
import pandas as pd
from scipy.stats import mannwhitneyu
from announcements import classify, tickers
from vss import klines
from vss.config import DATA_DIR, OUT_DIR

MIN, HR, DAY = 60_000, 3_600_000, 86_400_000


def measures(t, c, qv, bt, bc, T):
    def ret(a, b, tt, cc):
        # last bar that has CLOSED by time x: start <= x - 1 min (a bar stamped s covers [s, s + 1 min))
        i = np.searchsorted(tt, a - MIN, "right") - 1; j = np.searchsorted(tt, b - MIN, "right") - 1
        if i <= 0 or j <= 0 or j >= len(tt) or a - (tt[i] + MIN) > 5*MIN or b - (tt[j] + MIN) > 5*MIN:
            return np.nan
        return cc[j]/cc[i] - 1
    out = {}
    for lab, a, b in (("24h", T - 24*HR, T - MIN), ("72_24", T - 72*HR, T - 24*HR), ("6h", T - 6*HR, T - MIN)):
        r = ret(a, b, t, c); rb = ret(a, b, bt, bc)
        out[f"ar_{lab}"] = r - rb if np.isfinite(r) and np.isfinite(rb) else np.nan
    i30, i0 = np.searchsorted(t, T - 31*DAY), np.searchsorted(t, T - DAY)
    if i0 - i30 < 20*1440:
        return None
    base = pd.Series(qv[i30:i0]).groupby(np.arange(i0 - i30)//1440).sum().median()
    for lab, h in (("24h", 24), ("6h", 6)):
        i = np.searchsorted(t, T - h*HR); j = np.searchsorted(t, T - MIN, "right")      # bars starting <= T - 1 min have closed by T
        out[f"vr_{lab}"] = qv[i:j].sum()/(base*h/24) if base > 0 else np.nan
    return out


def main() -> int:
    A = pd.read_parquet(DATA_DIR / "news/announcements.parquet")
    A = A[(A.venue == "binance") & (A.published_ts >= 1722470400000)]
    perps = {p.split("-1m")[0] for p in os.listdir(DATA_DIR / "klines/um") if p.endswith("-1m.parquet")}
    ev = []
    for r in A.itertuples():
        kind, side = classify(r.title)
        if kind not in ("listing", "airdrop"):
            continue
        for tk in tickers(r, kind):
            for sym in (f"{tk}USDT", f"1000{tk}USDT"):
                if sym in perps:
                    ev.append((sym, int(r.published_ts), kind)); break
    E = pd.DataFrame(ev, columns=["symbol", "pub", "kind"]).drop_duplicates(["symbol", "pub"])
    allpub = E.groupby("symbol").pub.apply(list).to_dict()
    b = klines.load("um", "BTCUSDT"); bt, bc = b.ts.to_numpy(), b.close.to_numpy(float)
    rng = np.random.default_rng(0); rows = []
    for sym, g in E.groupby("symbol"):
        d = klines.load("um", sym); t, c, qv = d.ts.to_numpy(), d.close.to_numpy(float), d.quote_volume.to_numpy(float)
        for T in g.pub:
            m = measures(t, c, qv, bt, bc, T)
            if not m:
                continue
            rows.append({"symbol": sym, "T": T, "event": 1, **m})
            for _ in range(10):                                  # matched controls: same coin, prior 90 days, same hour
                for _try in range(20):
                    Tc = T - int(rng.integers(8, 90))*DAY
                    if all(abs(Tc - x) > 7*DAY for x in allpub[sym]) and Tc - 31*DAY > t[0]:
                        mc = measures(t, c, qv, bt, bc, Tc)
                        if mc:
                            rows.append({"symbol": sym, "T": T, "event": 0, **mc}); break
    X = pd.DataFrame(rows); X.to_parquet(OUT_DIR / "pre_footprint.parquet", index=False)
    ev, ct = X[X.event == 1], X[X.event == 0]
    print(f"{len(ev)} events, {len(ct)} matched controls ({ev.symbol.nunique()} coins)")
    res = {}
    for col in ("ar_72_24", "ar_24h", "ar_6h"):
        cm = ct.groupby(["symbol", "T"])[col].mean(); e = ev.set_index(["symbol", "T"])[col]
        dlt = (e - cm.reindex(e.index)).dropna().to_numpy()
        bs = [dlt[rng.integers(0, len(dlt), len(dlt))].mean() for _ in range(2000)]
        lo, hi = np.percentile(bs, [2.5, 97.5])
        res[col] = {"event_mean": float(ev[col].mean()), "ctrl_mean": float(ct[col].mean()), "diff": float(dlt.mean()), "lo": float(lo), "hi": float(hi),
                    "event_median": float(ev[col].median()), "ctrl_median": float(ct[col].median())}
        print(f"  {col:<9} event mean {ev[col].mean()*100:+.2f}% (median {ev[col].median()*100:+.2f}%)  control {ct[col].mean()*100:+.2f}% (median {ct[col].median()*100:+.2f}%)  "
              f"diff {dlt.mean()*100:+.2f}pp [{lo*100:+.2f},{hi*100:+.2f}]")
    for col in ("vr_24h", "vr_6h"):
        p = mannwhitneyu(ev[col].dropna(), ct[col].dropna(), alternative="greater").pvalue
        res[col] = {"event_median": float(ev[col].median()), "ctrl_median": float(ct[col].median()), "p": float(p),
                    "event_p90": float(ev[col].quantile(.9)), "ctrl_p90": float(ct[col].quantile(.9))}
        print(f"  {col:<9} event median {ev[col].median():.2f}x (p90 {ev[col].quantile(.9):.2f}x)  control median {ct[col].median():.2f}x (p90 {ct[col].quantile(.9):.2f}x)  Mann-Whitney p {p:.4f}")
    passed = bool(res["ar_24h"]["lo"] > 0 and res["vr_24h"]["event_median"] > res["vr_24h"]["ctrl_median"] and res["vr_24h"]["p"] < 0.01)
    print("\nVERDICT (a pre-announcement footprint exists):", "PASS" if passed else "FAIL")
    res["pass"] = passed
    (OUT_DIR / "pre_footprint.json").write_text(json.dumps(res, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
