#!/usr/bin/env python3
"""
Find this week's 100x/100x volume spikes and build 5m chart windows.

    python weekly_spikes.py --days 7 --top 10

Spike definition follows the Pine "God of Scalper" convention used throughout
this project: on a 1-minute chart BOTH legs are 1-minute readings, so

    "5m" reading = volume / volume[1]              (prev_ratio)
    "1m" reading = volume / SMA(volume[1..10])     (ma_ratio)

and a qualifying spike needs BOTH at or above 100x, plus a minimum dollar volume
so that a 100x multiple of almost nothing does not qualify.

One chart per token. Where a token spikes more than once in the window the LAST
qualifying spike is used, since that is the one still in play.

Each chart window runs from 24 hours BEFORE the spike to 23 hours after, drawn
on 5-minute candles — 564 bars — with the spike bar marked. Outputs a JSON
payload for the chart page.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

from vss import klines                                        # noqa: E402
from vss.config import DATA_DIR, OUT_DIR                      # noqa: E402

BEFORE_H, AFTER_H, MA_N = 24, 23, 10


def exclusion_set(top_n: int) -> tuple[set, set]:
    """
    (majors, stablecoins) to exclude, by live CoinGecko market-cap rank.

    Rank rather than a hand-written list, so "major" is a measured property and
    the filter does not quietly go stale as the market reorders. Stablecoins come
    from CoinGecko's own category, with a hardcoded fallback because a pegged
    asset spiking 100x on volume is a depeg or a listing artefact, never the
    event we are looking for.
    """
    import json as _json
    import urllib.request as _u
    FALLBACK_STABLE = {"USDT", "USDC", "FDUSD", "TUSD", "DAI", "BUSD", "USDE",
                       "USDS", "USD1", "PYUSD", "USDG", "EURI", "EURT", "LUSD",
                       "FRAX", "GUSD", "USDP", "SUSD", "USDD", "CRVUSD", "XUSD"}
    majors, stables = set(), set(FALLBACK_STABLE)
    try:
        url = ("https://api.coingecko.com/api/v3/coins/markets?vs_currency=usd"
               f"&order=market_cap_desc&per_page={max(top_n, 100)}&page=1")
        rows = _json.load(_u.urlopen(url, timeout=60))
        for i, c in enumerate(rows):
            if i < top_n:
                majors.add(c["symbol"].upper())
    except Exception as e:                                     # noqa: BLE001
        print(f"  ! CoinGecko markets unavailable ({str(e)[:50]}); "
              f"using fallback majors", flush=True)
        majors |= {"BTC", "ETH", "SOL", "BNB", "XRP", "TRX", "DOGE", "ADA",
                   "LINK", "XLM", "BCH", "LTC", "AVAX", "XMR", "DOT", "UNI",
                   "HYPE", "ZEC", "LEO", "WBT", "TON", "SHIB", "HBAR", "SUI"}
    try:
        url = ("https://api.coingecko.com/api/v3/coins/markets?vs_currency=usd"
               "&category=stablecoins&per_page=100&page=1")
        for c in _json.load(_u.urlopen(url, timeout=60)):
            stables.add(c["symbol"].upper())
    except Exception:                                          # noqa: BLE001
        pass
    majors -= stables
    return majors, stables


def scan(sym: str, t0: int, t1: int, thr: float, min_qv: float):
    try:
        d = klines.load("um", sym)
    except Exception:                                          # noqa: BLE001
        return None
    if len(d) < 5000:
        return None
    ts = d["ts"].to_numpy()
    v = d["volume"].to_numpy(dtype=float)
    qv = d["quote_volume"].to_numpy(dtype=float)
    s = pd.Series(v)
    prev = s.shift(1).to_numpy()
    ma = s.shift(1).rolling(MA_N, min_periods=MA_N).mean().to_numpy()
    with np.errstate(divide="ignore", invalid="ignore"):
        r5 = np.where(prev > 0, v/prev, np.nan)
        r1 = np.where(ma > 0, v/ma, np.nan)
    win = (ts >= t0) & (ts <= t1)
    hit = win & (r5 >= thr) & (r1 >= thr) & (qv >= min_qv)
    hit = np.nan_to_num(hit, nan=0).astype(bool)
    if not hit.any():
        return None
    idx = np.flatnonzero(hit)
    last = int(idx[-1])                       # the most recent qualifying spike
    return {"symbol": sym, "i": last, "ts": int(ts[last]),
            "r5": float(r5[last]), "r1": float(r1[last]),
            "qv": float(qv[last]), "n_spikes": int(len(idx)),
            "all_ts": [int(x) for x in ts[idx]]}


def window(sym: str, i: int):
    """5-minute candles from -24h to +23h around bar i, plus outcome stats."""
    d = klines.load("um", sym)
    lo = max(i - BEFORE_H*60, 0)
    hi = min(i + AFTER_H*60 + 1, len(d))
    w = d.iloc[lo:hi][["ts", "open", "high", "low", "close", "quote_volume"]].copy()
    w["b5"] = w["ts"] // 300_000
    g = w.groupby("b5")
    c5 = pd.DataFrame({
        "t": g["ts"].first(), "o": g["open"].first(), "h": g["high"].max(),
        "l": g["low"].min(), "c": g["close"].last(), "v": g["quote_volume"].sum(),
    }).reset_index(drop=True)
    spike_t = int(d["ts"].iloc[i])
    spike_bucket = spike_t // 300_000
    c5["spike"] = (c5["t"] // 300_000 == spike_bucket).astype(int)
    after = d.iloc[i+1:hi]
    entry = float(d["open"].iloc[i+1]) if i+1 < len(d) else np.nan
    stats = {}
    if np.isfinite(entry) and entry > 0 and len(after):
        stats = {
            "entry": entry,
            "max_gain": float(after["high"].max()/entry - 1.0),
            "min_draw": float(after["low"].min()/entry - 1.0),
            "end_ret": float(after["close"].iloc[-1]/entry - 1.0),
            "hours_after": round(len(after)/60, 1),
        }
    px = float(d["close"].iloc[i])
    pre = d.iloc[max(i-1440, 0):i]
    stats["px"] = px
    stats["pre_24h_qv"] = float(pre["quote_volume"].sum()) if len(pre) else np.nan
    return c5, stats, spike_t


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--thr", type=float, default=100.0)
    ap.add_argument("--min-qv", type=float, default=5_000.0)
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--end", default=None,
                    help="last day of the window, YYYY-MM-DD (default: latest data)")
    ap.add_argument("--out", default="weekly_spikes")
    ap.add_argument("--exclude-top", type=int, default=50,
                    help="drop the N largest coins by market cap (0 = keep all)")
    ap.add_argument("--no-candles", action="store_true",
                    help="skip the 5m chart window (table-only output)")
    ap.add_argument("--keep-stables", action="store_true",
                    help="do NOT filter stablecoins")
    a = ap.parse_args()

    syms = klines.stored_symbols("um")
    majors, stables = (exclusion_set(a.exclude_top) if a.exclude_top
                       else (set(), set()))
    if a.keep_stables:
        stables = set()

    def base_of(sym: str) -> str:
        b = sym[:-4] if sym.endswith("USDT") else sym
        return b[4:] if b.startswith("1000") else b

    dropped = [s for s in syms if base_of(s) in majors or base_of(s) in stables]
    syms = [s for s in syms if s not in dropped]
    last_ts = max(int(klines.load("um", s)["ts"].iloc[-1]) for s in syms[:15])
    if a.end:
        t1 = int(pd.Timestamp(a.end, tz="UTC").timestamp()*1000) + 86_399_000
        t1 = min(t1, last_ts)
    else:
        t1 = last_ts
    t0 = t1 - a.days*86_400_000
    print(f"scanning {len(syms)} symbols | "
          f"{pd.to_datetime(t0, unit='ms', utc=True):%Y-%m-%d %H:%M} .. "
          f"{pd.to_datetime(t1, unit='ms', utc=True):%Y-%m-%d %H:%M} UTC")
    print(f"condition: 5m reading >= {a.thr:.0f}x AND 1m reading >= {a.thr:.0f}x"
          f" AND spike volume >= ${a.min_qv:,.0f}")
    if dropped:
        shown = ", ".join(sorted(base_of(x) for x in dropped)[:18])
        print(f"excluded {len(dropped)} symbols "
              f"(top-{a.exclude_top} by market cap + stablecoins): {shown}"
              f"{' …' if len(dropped) > 18 else ''}")
    print(f"scanning {len(syms)} remaining symbols\n", flush=True)

    found = []
    for k, s in enumerate(syms, 1):
        r = scan(s, t0, t1, a.thr, a.min_qv)
        if r:
            found.append(r)
        if k % 120 == 0:
            print(f"  {k}/{len(syms)} scanned, {len(found)} tokens qualify",
                  flush=True)
    if not found:
        sys.exit("no tokens met the condition this week")
    F = pd.DataFrame(found).sort_values("r1", ascending=False)
    print(f"\n{len(F)} tokens qualified. Ranking by the 1m reading.\n")
    print(f"  {'#':<4}{'token':<16}{'5m x':>9}{'1m x':>9}{'spike $':>12}"
          f"{'spikes':>8}  spike time (UTC)")
    out = []
    for n, (_, r) in enumerate(F.head(a.top).iterrows(), 1):
        c5, st, spike_t = window(r["symbol"], int(r["i"]))
        if a.no_candles:
            c5 = c5.iloc[0:0]
        print(f"  {n:<4}{r['symbol']:<16}{r['r5']:>9,.0f}{r['r1']:>9,.0f}"
              f"{r['qv']:>12,.0f}{int(r['n_spikes']):>8}  "
              f"{pd.to_datetime(spike_t, unit='ms', utc=True):%Y-%m-%d %H:%M}")
        out.append({
            "rank": n, "symbol": r["symbol"],
            "r5": r["r5"], "r1": r["r1"], "qv": r["qv"],
            "n_spikes": int(r["n_spikes"]), "spike_ts": spike_t,
            "stats": {k: (None if (isinstance(v, float) and not np.isfinite(v))
                          else v) for k, v in st.items()},
            "candles": [[int(t), float(o), float(h), float(l), float(c),
                         float(vv), int(sp)]
                        for t, o, h, l, c, vv, sp in
                        zip(c5["t"], c5["o"], c5["h"], c5["l"], c5["c"],
                            c5["v"], c5["spike"])],
        })
    payload = {"generated": pd.Timestamp.now(tz="UTC").isoformat(),
               "window_from": int(t0), "window_to": int(t1),
               "threshold": a.thr, "min_qv": a.min_qv,
               "excluded": len(dropped), "exclude_top": a.exclude_top,
               "n_qualified": int(len(F)), "tokens": out}
    p = OUT_DIR / f"{a.out}.json"
    p.write_text(json.dumps(payload))
    F.drop(columns=["all_ts"]).to_csv(OUT_DIR / f"{a.out}.csv", index=False)
    print(f"\n-> {p}  ({p.stat().st_size/1e6:.1f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
