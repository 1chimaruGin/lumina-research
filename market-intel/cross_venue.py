#!/usr/bin/env python3
"""
What the other exchanges were doing at every spike on the two-month page.

    python cross_venue.py two_month_spikes two_month_cross

For each Binance spike row, and for each of Bybit, OKX and Aster that list the
same coin, from that venue's own one-minute candles:
  * did the coin ALSO spike there (both readings >= 100x within +-5 min),
    or at least react (1m reading >= 20x within +-5 min);
  * which exchange's volume took off FIRST, and by how many minutes -- the first
    minute in the 30 before to 5 after where the 1m reading clears 20x, compared
    across all venues including Binance;
  * how the spike minute's dollar volume split across the exchanges;
  * whether that venue's price had already moved in the 5 minutes before.

Coins are matched on the underlying asset, not the ticker: a leading 1000 /
10000 / 1000000 is a contract multiplier (1000BONKUSDT is BONK), so it is
stripped -- but only when it is 1 followed by at least three zeros, so 1INCH and
0G keep their names. Prices differ by that multiplier across venues, so only
returns and dollar volumes are compared, never price levels.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vss import klines                                         # noqa: E402
from vss.config import DATA_DIR, OUT_DIR                       # noqa: E402

VENUES = ["bybit", "okx", "aster"]
MIN = 60_000
MULT = re.compile(r"^(10{3,})(?=[A-Z])")


def coin(base: str) -> str:
    return MULT.sub("", base.upper())


def binance_coin(sym: str) -> str:
    return coin(sym[:-4] if sym.endswith("USDT") else sym)


def ratios(df):
    v = df.volume.to_numpy(float)
    s = pd.Series(v)
    prev = s.shift(1).to_numpy()
    ma = s.shift(1).rolling(10, min_periods=10).mean().to_numpy()
    with np.errstate(divide="ignore", invalid="ignore"):
        r5 = np.where(prev > 0, v/prev, np.nan)
        r1 = np.where(ma > 0, v/ma, np.nan)
    return r5, r1


def window(df, t, before=30, after=5):
    lo = t - before*MIN
    hi = t + after*MIN
    return df[(df.ts >= lo - 11*MIN) & (df.ts <= hi)].reset_index(drop=True)


def onset(df, t, move, ref_ts):
    """First minute in [t-10, t] where this venue's price has covered half of
    Binance's move from ref_ts to t, in the same direction. None if never."""
    if not move:
        return None
    w = df[(df.ts >= ref_ts) & (df.ts <= t)]
    if w.empty or w.ts.iloc[0] != ref_ts:
        return None
    ref = float(w.close.iloc[0])
    if ref <= 0:
        return None
    path = w.close.to_numpy(float)/ref - 1
    hit = np.flatnonzero(np.sign(move)*path >= 0.5*abs(move))
    return int(w.ts.iloc[hit[0]]) if len(hit) else None


def venue_view(df, t, name):
    """Everything about one venue in the minutes around the Binance spike at t."""
    w = window(df, t)
    if w.empty or w.ts.max() < t:
        return None
    r5, r1 = ratios(w)
    qv = w.quote_volume.to_numpy(float)
    ts = w.ts.to_numpy()
    cl = w.close.to_numpy(float)
    near = (ts >= t - 5*MIN) & (ts <= t + 5*MIN) & (qv >= 1_000)
    spiked = bool(np.any(near & (r5 >= 100) & (r1 >= 100)))
    reacted = bool(np.any(near & (r1 >= 20)))
    zone = (ts >= t - 30*MIN) & (ts <= t + 5*MIN) & (qv >= 1_000) & (r1 >= 20)
    first = int(ts[zone][0]) if zone.any() else None
    at = np.flatnonzero(ts == t)
    spike_qv = float(qv[at[0]]) if len(at) else 0.0
    i5 = np.flatnonzero(ts == t - 5*MIN)
    i1 = np.flatnonzero(ts == t - MIN)
    pre5 = (float(cl[i1[0]]/cl[i5[0]] - 1) if len(i5) and len(i1) and cl[i5[0]] > 0
            else None)
    spk_ret = (float(cl[at[0]]/cl[at[0]-1] - 1) if len(at) and at[0] > 0 and cl[at[0]-1] > 0
               else None)
    r1_at = float(r1[at[0]]) if len(at) and np.isfinite(r1[at[0]]) else None
    return {"venue": name, "spiked": spiked, "reacted": reacted, "first": first,
            "qv": spike_qv, "pre5": pre5, "ret": spk_ret, "r1": r1_at}


def main() -> int:
    src = sys.argv[1] if len(sys.argv) > 1 else "two_month_spikes"
    dst = sys.argv[2] if len(sys.argv) > 2 else "two_month_cross"
    D = json.loads((OUT_DIR / f"{src}.json").read_text())

    listing = {}
    ends = {}
    for v in VENUES:
        u = json.loads((DATA_DIR / "klines" / v / "_universe.json").read_text())
        ends[v] = u["to"]
        for s in u["symbols"]:
            listing.setdefault(coin(s["base"]), {})[v] = s["id"]

    cache = {}

    def load(v, sid):
        k = (v, sid)
        if k not in cache:
            p = DATA_DIR / "klines" / v / f"{sid}-1m.parquet"
            cache[k] = pd.read_parquet(p) if p.exists() else pd.DataFrame()
        return cache[k]

    n = 0
    for d in D["days"]:
        for t in d["tokens"]:
            ts = int(t["spike_ts"])
            c = binance_coin(t["symbol"])
            b = klines.load("um", t["symbol"],
                            start=pd.Timestamp(ts - 45*MIN, unit="ms", tz="UTC"),
                            end=pd.Timestamp(ts + 6*MIN, unit="ms", tz="UTC"))
            views = [venue_view(b, ts, "binance")] if not b.empty else []
            listed = ["binance"]
            covered = True
            for v in VENUES:
                sid = listing.get(c, {}).get(v)
                if not sid:
                    continue
                listed.append(v)
                if ts > ends[v]:
                    covered = False
                    continue
                df = load(v, sid)
                if df.empty:
                    continue
                vv = venue_view(df, ts, v)
                if vv:
                    views.append(vv)
            views = [x for x in views if x]
            # Who moved PRICE first. Reference = the close 11 minutes before the
            # spike; the move = Binance's change from there to the spike close.
            # A volume burst half an hour earlier is not the same event, so the
            # earlier 30-minute volume test is not used to name a leader.
            ref_ts = ts - 11*MIN
            bw = b[(b.ts == ref_ts) | (b.ts == ts)]
            move = (float(bw.close.iloc[-1]/bw.close.iloc[0] - 1)
                    if len(bw) == 2 and bw.close.iloc[0] > 0 else None)
            frames = {"binance": b}
            for v in VENUES:
                sid = listing.get(c, {}).get(v)
                if sid and ts <= ends[v]:
                    df_ = load(v, sid)
                    if not df_.empty:
                        frames[v] = df_
            ons = {v: onset(f, ts, move, ref_ts) for v, f in frames.items()}
            for x in views:
                x["onset"] = ons.get(x["venue"])
            got = {v: o for v, o in ons.items() if o is not None}
            leader, lead_min = None, 0
            if got and move and abs(move) >= 0.01:
                earliest = min(got.values())
                firsts_v = sorted(v for v, o in got.items() if o == earliest)
                bo = got.get("binance")
                if bo == earliest:
                    leader = "same minute" if len(firsts_v) > 1 else "binance"
                else:
                    leader = firsts_v[0] if len(firsts_v) == 1 else "+".join(firsts_v)
                    lead_min = int((bo - earliest)//MIN) if bo is not None else 0
            elif move is not None and abs(move) < 0.01:
                leader = "no clear move"
            tot = sum(x["qv"] for x in views)
            bin_qv = next((x["qv"] for x in views if x["venue"] == "binance"), 0.0)
            others = [x for x in views if x["venue"] != "binance"]
            t["xv"] = {
                "coin": c, "listed": listed, "covered": covered,
                "n_listed": len(listed),
                "n_spiked": 1 + sum(x["spiked"] for x in others),
                "n_reacted": 1 + sum(x["reacted"] for x in others),
                "spiked_on": [x["venue"] for x in others if x["spiked"]],
                "reacted_on": [x["venue"] for x in others if x["reacted"]],
                "leader": leader, "lead_min": lead_min, "move": move,
                "binance_share": (bin_qv/tot) if tot > 0 else None,
                "total_qv": tot,
                "venues": views,
            }
            n += 1
        print(f"  {d['date']} done", flush=True) if n % 100 < len(d["tokens"]) else None
    (OUT_DIR / f"{dst}.json").write_text(json.dumps(D))
    rows = [t["xv"] for d in D["days"] for t in d["tokens"]]
    print(f"\n{n} rows -> {dst}.json")
    print(f"listed elsewhere: {np.mean([r['n_listed'] > 1 for r in rows]):.0%} | "
          f"also spiked elsewhere: {np.mean([r['n_spiked'] > 1 for r in rows]):.0%} | "
          f"reacted elsewhere: {np.mean([r['n_reacted'] > 1 for r in rows]):.0%}")
    lead = pd.Series([r["leader"] for r in rows]).value_counts(dropna=False)
    print("who moved first:", lead.to_dict())
    return 0


if __name__ == "__main__":
    sys.exit(main())
