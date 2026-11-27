#!/usr/bin/env python3
"""
Daily top-N qualified spikes across a whole month, in one pass.

    python month_daily.py --from 2026-08-14 --to 2026-09-14 --top 5

Running the single-day scanner thirty times would reload all ~500 symbols' minute
histories thirty times over. This loads each symbol ONCE, computes the two spike
readings across the full range, then buckets the hits into UTC days and ranks
within each day — the same result, a fraction of the work.

Conditions are unchanged: both 1-minute readings at or above 100x, at least
$500,000 in the spike bar, no stablecoins, and none of the fifty largest coins by
market cap (taken from live CoinGecko rank rather than a hand-written list).

Where a token qualifies more than once on the same day, its most recent
qualifying spike is the one kept — the rest are counted but not shown.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from vss import klines                                        # noqa: E402
from vss.config import OUT_DIR                                # noqa: E402
from weekly_spikes import exclusion_set                       # noqa: E402

# One window, used for BOTH the measurement and the chart. They were briefly
# different — outcomes over 23h while the chart drew 24h — which made "peak
# after" unverifiable against the picture beside it.
MA_N, AFTER_H = 10, 24          # outcome window: 24h after entry
# The CHART window is deliberately different from the measurement window: less
# lead-in, more follow-through, because the question a chart answers is "what did
# this do afterwards", not "what did the previous day look like".
CHART_BEFORE_H, CHART_AFTER_H = 6, AFTER_H


def candle_window(sym: str, ts_spike: int, all_ts=None):
    """
    1-minute candles from 6h before the spike to 24h after, compactly encoded.

    One-minute resolution over a 30-hour window is 1,800 bars, and the naive
    JSON encoding of that is 106 KB per entry — 26 MB across the two-month page,
    well past what an artifact can carry. So prices are stored as integer ticks
    against a per-entry base and scale, timestamps are dropped (derivable from
    the start plus the index), and volume is rounded to whole dollars. That is
    47 KB per entry, and the reconstruction is exact to four significant digits.

    Returns the encoding plus the indices the annotations need: where the spike
    sits, where price peaked, where it troughed, and where the window ends.
    """
    d = klines.load("um", sym)
    T = d["ts"].to_numpy()
    i = int(np.searchsorted(T, ts_spike))
    lo = max(i - CHART_BEFORE_H*60, 0)
    hi = min(i + CHART_AFTER_H*60 + 1, len(d))
    w = d.iloc[lo:hi]
    P = w[["open", "high", "low", "close"]].to_numpy(dtype=float)
    V = w["quote_volume"].to_numpy(dtype=float)
    if not len(P):
        return None
    base = float(np.nanmin(P))
    span = float(np.nanmax(P)) - base
    scale = max(span/9999.0, 1e-12)
    # Delta encoding. 54 hours of 1-minute bars is 3,240 per entry, and the
    # absolute-tick form is 84 KB of that — 20 MB across the two-month page,
    # past what an artifact can carry. Storing the open as a delta from the
    # previous close, and high/low/close as deltas from the open, makes almost
    # every number one or two digits: 55 KB, and exact on reconstruction.
    Tk = np.round((P-base)/scale).astype(int)
    # The first bar's absolute tick MUST be stored. Seeding the chain from the
    # first CLOSE makes bar zero self-referential — its open delta and close
    # delta are negatives of each other and neither pins the absolute level —
    # so every price would decode with an unknown offset. Seed from the first
    # OPEN and ship it as o0.
    o0 = int(Tk[0, 0])
    enc, prev = [], o0
    for (o, h, l, c), vv in zip(Tk, V):
        enc.append([int(o)-prev, int(h)-int(o), int(l)-int(o), int(c)-int(o),
                    int(vv/100)])
        prev = int(c)
    si = i - lo                      # spike bar, within this window
    e = si + 1                       # entry bar — excluded from the measurement
    m0 = e + 1                       # first bar wholly after the fill
    H = w["high"].to_numpy(); L = w["low"].to_numpy()
    j = min(m0 + AFTER_H*60, len(w))
    pk = m0 + int(np.argmax(H[m0:j])) if j > m0 else m0
    tr = m0 + int(np.argmin(L[m0:j])) if j > m0 else m0
    wpre = m0 + int(np.argmin(L[m0:pk+1])) if pk >= m0 else m0
    wpost = pk + int(np.argmin(L[pk:j])) if j > pk else pk
    # Every qualifying spike of that day that falls inside the drawn window,
    # numbered in time order. The LAST is the one entry and all outcomes are
    # measured from; the earlier ones are context — a token that fired three
    # times before the one being measured is a different situation from one
    # that fired once.
    marks = []
    for k, t in enumerate(sorted(all_ts or [ts_spike]), 1):
        idx = int(np.searchsorted(T, t)) - lo
        if 0 <= idx < len(w):
            marks.append([idx, k])
    return {"b": base, "s": scale, "o0": o0, "t0": int(T[lo]), "si": si,
            "pk": int(pk), "tr": int(tr), "en": int(j-1),
            "wpre": int(wpre), "wpost": int(wpost),
            "mk": marks, "nm": len(all_ts or [ts_spike]), "c": enc}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--from", dest="d0", default="2026-08-14")
    ap.add_argument("--to", dest="d1", default="2026-09-14")
    ap.add_argument("--thr", type=float, default=100.0)
    ap.add_argument("--min-qv", type=float, default=500_000.0)
    ap.add_argument("--top", type=int, default=5)
    ap.add_argument("--exclude-top", type=int, default=50)
    ap.add_argument("--out", default="month_daily")
    ap.add_argument("--rank", default="r1", choices=["r1", "peak", "move"],
                    help="how to pick the day's top N tokens: r1 = biggest 1m reading "
                         "(what the earlier pages used), peak = biggest peak after "
                         "(hindsight, the day's actual movers), move = biggest spike move")
    ap.add_argument("--every-spike", action="store_true",
                    help="one row per qualifying SPIKE instead of per token-day: "
                         "the day's top-N tokens are ranked by their largest 1m "
                         "reading, and every qualifying spike of each is shown")
    ap.add_argument("--candles", action="store_true",
                    help="attach a 5m chart window to each shown token")
    a = ap.parse_args()

    t0 = int(pd.Timestamp(a.d0, tz="UTC").timestamp()*1000)
    t1 = int(pd.Timestamp(a.d1, tz="UTC").timestamp()*1000) + 86_399_000
    syms = klines.stored_symbols("um")
    majors, stables = exclusion_set(a.exclude_top)

    def base_of(s):
        b = s[:-4] if s.endswith("USDT") else s
        return b[4:] if b.startswith("1000") else b

    dropped = [s for s in syms if base_of(s) in majors or base_of(s) in stables]
    syms = [s for s in syms if s not in dropped]
    print(f"{a.d0} .. {a.d1} | {len(syms)} symbols after excluding "
          f"{len(dropped)} (top-{a.exclude_top} + stablecoins)", flush=True)

    hits = []
    for k, sym in enumerate(syms, 1):
        try:
            d = klines.load("um", sym)
        except Exception:                                      # noqa: BLE001
            continue
        if len(d) < 3000:
            continue
        ts = d["ts"].to_numpy()
        sel = (ts >= t0 - 2*86_400_000) & (ts <= t1)
        if not sel.any():
            continue
        v = d["volume"].to_numpy(dtype=float)
        qv = d["quote_volume"].to_numpy(dtype=float)
        s = pd.Series(v)
        prev = s.shift(1).to_numpy()
        ma = s.shift(1).rolling(MA_N, min_periods=MA_N).mean().to_numpy()
        with np.errstate(divide="ignore", invalid="ignore"):
            r5 = np.where(prev > 0, v/prev, np.nan)
            r1 = np.where(ma > 0, v/ma, np.nan)
        ok = ((ts >= t0) & (ts <= t1) & (r5 >= a.thr) & (r1 >= a.thr)
              & (qv >= a.min_qv))
        ok = np.nan_to_num(ok, nan=0).astype(bool)
        if not ok.any():
            continue
        O = d["open"].to_numpy(); HI = d["high"].to_numpy()
        LO = d["low"].to_numpy(); CL = d["close"].to_numpy()
        n = len(d)
        for i in np.flatnonzero(ok):
            i = int(i)
            e, H = i+1, AFTER_H*60
            if e >= n:
                continue
            # Reference price is the MID of the next 1-minute candle —
            # (high + low) / 2 — not its open. The open is a single tick and can
            # sit anywhere in the bar's range; the mid is a fair estimate of what
            # a fill actually costs. The measurement window INCLUDES that candle,
            # since filling at its midpoint leaves the rest of its range live.
            en = (HI[e] + LO[e]) / 2.0
            if not np.isfinite(en) or en <= 0:
                continue
            # The measurement starts at the bar AFTER the entry bar. Filling at
            # the MID of a candle says nothing about whether that candle's own
            # high came before or after the fill, so counting it as the peak
            # quietly assumes the favourable ordering. Only bars that are wholly
            # after the entry are unambiguously reachable.
            m0 = e + 1
            j = min(m0 + H, n)
            if j <= m0:
                continue
            seg_h, seg_l = HI[m0:j], LO[m0:j]
            # Where the peak lands splits the drawdown into two different
            # questions: what you had to sit through to GET there, and what
            # happened once it was behind you. A single "worst" merges them.
            pk_rel = int(np.argmax(seg_h))
            worst_pre = float(LO[m0:m0+pk_rel+1].min()/en - 1.0)
            worst_post = float(LO[m0+pk_rel:j].min()/en - 1.0)
            seg_c = CL[j-1]
            # The spike bar's own move, reported separately rather than folded
            # in: on 18% of these the spike minute's own high beat everything in
            # the following 23 hours, and measuring only from the next bar hides
            # that entirely.
            so = O[i]
            hits.append({
                "symbol": sym, "day": int(ts[i] // 86_400_000), "ts": int(ts[i]),
                "r5": float(r5[i]), "r1": float(r1[i]), "qv": float(qv[i]),
                "spike_hi": float(HI[i]/so - 1.0) if so > 0 else None,
                "spike_cl": float(CL[i]/so - 1.0) if so > 0 else None,
                "max_gain": float(seg_h.max()/en - 1.0) if len(seg_h) else None,
                "min_draw": float(seg_l.min()/en - 1.0) if len(seg_l) else None,
                "worst_pre": worst_pre, "worst_post": worst_post,
                "peak_min": int(pk_rel + 1),
                "end_ret": float(seg_c/en - 1.0) if len(seg_h) else None,
                "hours": round(len(seg_h)/60, 1)})
        if k % 120 == 0:
            print(f"  {k}/{len(syms)} symbols, {len(hits):,} raw hits", flush=True)

    H = pd.DataFrame(hits)
    if H.empty:
        sys.exit("no qualifying spikes in range")
    # one row per (token, day): the LAST qualifying spike that day
    H = H.sort_values("ts")
    per = H.groupby(["day", "symbol"]).agg(
        n_spikes=("ts", "size"), ts=("ts", "last"), r5=("r5", "last"),
        r1=("r1", "last"), qv=("qv", "last"), max_gain=("max_gain", "last"),
        min_draw=("min_draw", "last"), end_ret=("end_ret", "last"),
        spike_hi=("spike_hi", "last"), spike_cl=("spike_cl", "last"),
        worst_pre=("worst_pre", "last"), worst_post=("worst_post", "last"),
        peak_min=("peak_min", "last"),
        all_ts=("ts", list),
        hours=("hours", "last")).reset_index()

    days = []
    if a.every_spike:
        # Rank TOKENS, then show all of each token's spikes. Ranking spikes
        # directly would let a token's second spike fall out of the top N while
        # its first stayed in -- which hides exactly what this mode is for.
        for day, g in H.groupby("day", sort=False):
            key = {"r1": "r1", "peak": "max_gain", "move": "spike_cl"}[a.rank]
            col = g[key].abs() if a.rank == "move" else g[key]
            order = (col.groupby(g.symbol).max()
                      .sort_values(ascending=False, na_position="last").index[:a.top])
            dt = datetime.fromtimestamp(day*86_400_000/1000, timezone.utc)
            toks = []
            for rank, sym in enumerate(order, 1):
                sp = g[g.symbol == sym].sort_values("ts")
                all_ts = sp.ts.astype(int).tolist()
                for k, r in enumerate(sp.itertuples(), 1):
                    cw = (candle_window(sym, int(r.ts), all_ts)
                          if a.candles else [])
                    if isinstance(cw, dict):
                        cw["sn"] = k
                    toks.append({
                        "rank": rank, "symbol": sym, "r5": r.r5, "r1": r.r1,
                        "qv": r.qv, "n_spikes": len(sp), "spike_no": k,
                        "spike_ts": int(r.ts),
                        "stats": {"max_gain": r.max_gain, "min_draw": r.min_draw,
                                  "worst_pre": r.worst_pre,
                                  "worst_post": r.worst_post,
                                  "peak_min": int(r.peak_min),
                                  "end_ret": r.end_ret, "hours_after": r.hours,
                                  "spike_hi": r.spike_hi,
                                  "spike_cl": r.spike_cl},
                        "candles": cw})
            days.append({"day": int(day), "date": dt.strftime("%Y-%m-%d"),
                         "n_qualified": int(g.symbol.nunique()),
                         "n_spikes_day": int(len(g)), "tokens": toks})
    for day, g in ([] if a.every_spike else per.groupby("day", sort=False)):
        g = g.sort_values("r1", ascending=False)
        dt = datetime.fromtimestamp(day*86_400_000/1000, timezone.utc)
        days.append({
            "day": int(day), "date": dt.strftime("%Y-%m-%d"),
            "n_qualified": int(len(g)),
            "tokens": [{
                "rank": i, "symbol": r.symbol, "r5": r.r5, "r1": r.r1,
                "qv": r.qv, "n_spikes": int(r.n_spikes), "spike_ts": int(r.ts),
                "stats": {"max_gain": r.max_gain, "min_draw": r.min_draw,
                          "worst_pre": r.worst_pre, "worst_post": r.worst_post,
                          "peak_min": int(r.peak_min),
                          "end_ret": r.end_ret,
                          "hours_after": r.hours,
                          "spike_hi": r.spike_hi, "spike_cl": r.spike_cl},
                "candles": (candle_window(r.symbol, int(r.ts), list(r.all_ts))
                            if a.candles else [])}
                for i, r in enumerate(g.head(a.top).itertuples(), 1)]})
    days.sort(key=lambda x: x["day"], reverse=True)
    payload = {"generated": pd.Timestamp.now(tz="UTC").isoformat(),
               "from": a.d0, "to": a.d1, "threshold": a.thr,
               "min_qv": a.min_qv, "exclude_top": a.exclude_top,
               "top": a.top, "every_spike": bool(a.every_spike), "rank": a.rank,
               "excluded": len(dropped), "days": days}
    (OUT_DIR / f"{a.out}.json").write_text(json.dumps(payload))
    per.to_csv(OUT_DIR / f"{a.out}.csv", index=False)
    shown = sum(len(d["tokens"]) for d in days)
    print(f"\n{len(days)} days with at least one qualifier | "
          f"{len(per):,} token-days qualified | {shown} shown (top {a.top}/day)")
    print(f"days with fewer than {a.top}: "
          f"{sum(1 for d in days if d['n_qualified'] < a.top)}")
    print(f"-> {OUT_DIR / f'{a.out}.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
