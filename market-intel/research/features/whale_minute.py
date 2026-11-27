#!/usr/bin/env python3
"""
Who fired each spike, who was buying before it, and who arrived after.

    python whale_minute.py

Trade-level (aggTrades) features for every spike in prespike.csv. Three windows,
kept strictly apart so nothing leaks into the decision it is meant to inform:

  SPIKE   the spike minute itself            [ts, ts+60s)
  BEFORE  the 1 h and 6 h ending at the spike [ts-W, ts)
  AFTER   the 5 and 15 min after the minute   [ts+60s, ts+60s+W)
          -- only ever scored against an entry placed AFTER that window
             (confirm.csv peak_5 / peak_15), never the spike-time entry.

"Big" is defined two ways, because $10,000 is a whale on a $3M-a-day token and
noise on a $300M one:
  absolute   a single aggressive order >= $10,000 (and >= $50,000)
  relative   >= the 99th percentile of that token's own trade sizes over the
             24 h before the spike
"""

from __future__ import annotations

import sys
from concurrent.futures import ProcessPoolExecutor
from datetime import timedelta
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from vss import whales                                         # noqa: E402
from vss.config import OUT_DIR                                 # noqa: E402

MIN, HOUR = 60_000, 3_600_000


def gini(x):
    x = np.sort(x)
    n = len(x)
    if n == 0 or x.sum() <= 0:
        return np.nan
    return float((2*(np.arange(1, n+1)*x).sum())/(n*x.sum()) - (n+1)/n)


def _load_window(sym, lo, hi):
    """Only the trades in [lo, hi) from the day files that overlap it.

    Loading whole days per symbol ran the machine out of memory: the busiest
    token-day holds 9 million trades, and six workers each holding three such
    days is more than 15 GB. A filtered read keeps one spike's window at a time.
    """
    import pyarrow.parquet as pq
    d0 = pd.Timestamp(lo, unit="ms", tz="UTC").date()
    d1 = pd.Timestamp(hi, unit="ms", tz="UTC").date()
    frames, d = [], d0
    while d <= d1:
        path = whales.cache_path("um", sym, d)
        if path.exists():
            try:
                t = pq.read_table(path, columns=["transact_time", "usd", "is_buyer_maker",
                                                 "first_trade_id", "last_trade_id", "price"],
                                  filters=[("transact_time", ">=", lo),
                                           ("transact_time", "<", hi)])
                if t.num_rows:
                    frames.append(t.to_pandas())
            except Exception:                                   # noqa: BLE001
                pass
        d += timedelta(days=1)
    if not frames:
        return None
    return pd.concat(frames, ignore_index=True).sort_values("transact_time")


def one_symbol(args):
    sym, spikes = args
    out = []
    for ts in spikes:
        T = _load_window(sym, ts - 24*HOUR, ts + MIN + 15*MIN)
        if T is None:
            continue
        tt = T.transact_time.to_numpy()
        usd = T.usd.to_numpy(float)
        buy = ~T.is_buyer_maker.to_numpy(bool)
        fills = (T.last_trade_id - T.first_trade_id + 1).to_numpy(float)

        def sl(a, b):
            return slice(np.searchsorted(tt, a), np.searchsorted(tt, b))
        s24 = sl(ts - 24*HOUR, ts)
        s_m = sl(ts, ts + MIN)
        if s_m.stop - s_m.start < 5 or s24.stop - s24.start < 200:
            continue
        # coverage: the 24h look-back must actually be present
        if tt[s24.start] > ts - 23*HOUR:
            continue
        u24 = usd[s24]
        p99 = float(np.quantile(u24, 0.99))
        med24 = float(np.median(u24))
        rate24 = len(u24)/(24*60)
        big_thr = max(p99, 1.0)
        r = {"symbol": sym, "ts": int(ts), "p99_24h": p99, "med_trade_24h": med24}

        # ---------------- SPIKE MINUTE ----------------
        u, b, f, t_ = usd[s_m], buy[s_m], fills[s_m], tt[s_m]
        tot = u.sum()
        order = np.argsort(u)[::-1]
        r["m_n"] = len(u)
        r["m_usd"] = tot
        r["m_max_usd"] = float(u[order[0]])
        r["m_max_share"] = float(u[order[0]]/tot)
        r["m_top3_share"] = float(u[order[:3]].sum()/tot)
        r["m_max_vs_med24"] = float(u[order[0]]/med24) if med24 > 0 else np.nan
        r["m_max_is_buy"] = float(b[order[0]])
        r["m_buy_share"] = float(u[b].sum()/tot)
        for lab, thr in (("10k", 10_000), ("50k", 50_000), ("rel", big_thr)):
            big = u >= thr
            r[f"m_big{lab}_share"] = float(u[big].sum()/tot)
            r[f"m_big{lab}_n"] = int(big.sum())
            r[f"m_big{lab}_buy"] = (float(u[big & b].sum()/u[big].sum())
                                    if big.any() else np.nan)
        r["m_fills_max"] = float(f.max())
        r["m_fills_mean"] = float((f*u).sum()/tot)            # $-weighted
        r["m_gini"] = gini(u)
        r["m_secs"] = int(len(np.unique(t_//1000)))
        r["m_small_n"] = int((u < 1_000).sum())
        # the trigger: how much of the minute had traded when the biggest print hit
        cum = np.cumsum(u)/tot
        r["m_max_at_cum"] = float(cum[order[0]] - u[order[0]]/tot)
        r["m_max_sec"] = float((t_[order[0]] - ts)/1000)
        start = t_[0]
        r["m_burst10"] = float(u[t_ < start + 10_000].sum()/tot)
        firstbig = np.flatnonzero(u >= big_thr)
        r["m_firstbig_sec"] = float((t_[firstbig[0]] - ts)/1000) if len(firstbig) else np.nan
        r["m_firstbig_buy"] = float(b[firstbig[0]]) if len(firstbig) else np.nan
        r["m_first_trade_buy"] = float(b[0])
        r["m_first5_buy"] = float(u[:5][b[:5]].sum()/u[:5].sum())
        pr = T.price.to_numpy(float)[s_m]
        r["m_first_to_max_px"] = float(pr.max()/pr[0] - 1)
        r["m_first_to_min_px"] = float(pr.min()/pr[0] - 1)
        r["m_rate_vs_24h"] = len(u)/max(rate24, 1e-9)

        # ---------------- BEFORE ----------------
        for W, lab in ((HOUR, "1h"), (6*HOUR, "6h")):
            s_ = sl(ts - W, ts)
            uu, bb = usd[s_], buy[s_]
            tw = uu.sum()
            if tw <= 0 or len(uu) < 20:
                continue
            big = uu >= big_thr
            r[f"pre{lab}_buy_share"] = float(uu[bb].sum()/tw)
            r[f"pre{lab}_big_imb"] = float((uu[big & bb].sum() - uu[big & ~bb].sum())/tw)
            r[f"pre{lab}_big_share"] = float(uu[big].sum()/tw)
            r[f"pre{lab}_big_rate"] = (big.sum()/(W/MIN))/max(0.01*rate24, 1e-9)
            r[f"pre{lab}_big10k_buy_usd"] = float(uu[(uu >= 10_000) & bb].sum())
            r[f"pre{lab}_rate_vs_24h"] = (len(uu)/(W/MIN))/max(rate24, 1e-9)
        # the last 10 minutes: a stealth build right before the trigger
        s_ = sl(ts - 10*MIN, ts)
        uu, bb = usd[s_], buy[s_]
        if uu.sum() > 0 and len(uu) >= 5:
            big = uu >= big_thr
            r["pre10m_buy_share"] = float(uu[bb].sum()/uu.sum())
            r["pre10m_big_imb"] = float((uu[big & bb].sum() - uu[big & ~bb].sum())/uu.sum())
            r["pre10m_rate_vs_24h"] = (len(uu)/10)/max(rate24, 1e-9)

        # ---------------- AFTER (score against delayed entry only) ----------------
        s_h = sl(ts - HOUR, ts)
        small_h = (usd[s_h] < 1_000).sum()/60
        n_h = (s_h.stop - s_h.start)/60
        for W in (5, 15):
            s_ = sl(ts + MIN, ts + MIN + W*MIN)
            uu, bb, tq = usd[s_], buy[s_], tt[s_]
            if len(uu) < 5:
                continue
            tw = uu.sum()
            big = uu >= big_thr
            r[f"post{W}_small_rate"] = ((uu < 1_000).sum()/W)/max(small_h, 1e-9)
            r[f"post{W}_trade_rate"] = (len(uu)/W)/max(n_h, 1e-9)
            r[f"post{W}_buy_share"] = float(uu[bb].sum()/tw)
            r[f"post{W}_small_buy_share"] = (float(uu[(uu < 1_000) & bb].sum()/uu[uu < 1_000].sum())
                                             if (uu < 1_000).any() else np.nan)
            r[f"post{W}_big_imb"] = float((uu[big & bb].sum() - uu[big & ~bb].sum())/tw)
            r[f"post{W}_usd_vs_spike"] = float(tw/tot)
            r[f"post{W}_secs_share"] = len(np.unique(tq//1000))/(W*60)
        out.append(r)
    return out


def main() -> int:
    P = pd.read_csv(OUT_DIR / "prespike.csv")
    jobs = [(s, sorted(g.ts.astype(int).tolist())) for s, g in P.groupby("symbol")]
    rows = []
    with ProcessPoolExecutor(3) as ex:
        for k, res in enumerate(ex.map(one_symbol, jobs, chunksize=4), 1):
            rows += res
            if k % 100 == 0:
                print(f"  {k}/{len(jobs)} symbols, {len(rows):,} spikes", flush=True)
    W = pd.DataFrame(rows)
    W.to_csv(OUT_DIR / "whale_minute.csv", index=False)
    print(f"wrote whale_minute.csv {W.shape} ({len(W)/len(P):.0%} of spikes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
