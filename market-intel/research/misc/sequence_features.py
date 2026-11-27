#!/usr/bin/env python3
"""
The pattern actually described: repeated spikes, then a dip, then the pump.

    python sequence_features.py --barrier 0.20 --days 7

Everything tested so far treated each spike as an independent event. The
original observation was a SEQUENCE — a coin spikes several times across a few
days while its price stays low, dips, and then runs. That is a different object
and none of the single-event features can express it.

Built here, all knowable at the decision bar:

  n_spikes_3d / 7d / 14d   how many times it has spiked recently
  spike_span_d             days from first recent spike to this one
  spikes_per_day           intensity of the cluster
  ret_since_first_spike    price change since the cluster began  <- the "dip"
  dip_from_cluster_high    how far below the cluster's own high it now sits
  vol_trend                is spike volume growing across the cluster
  price_flat_while_spiking low price movement despite repeated spikes
                           (the "low value for these day" part)

Labels are also computed as EXCESS over the market. A coin that gains 50% while
everything gains 50% is not a pump signal, it is beta — and with BTC's own moves
in the sample, raw labels quietly reward market timing rather than coin
selection.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from vss import klines                                    # noqa: E402
from vss.config import DATA_DIR                           # noqa: E402


def build(ev: pd.DataFrame) -> pd.DataFrame:
    """Cluster features per spike-day, using only prior spikes of that symbol."""
    ev = ev.sort_values(["symbol", "ts"]).reset_index(drop=True)
    out = []
    for sym, g in ev.groupby("symbol", sort=False):
        ts = g["ts"].to_numpy()
        px = g["entry"].to_numpy() if "entry" in g else g["spike_qv"].to_numpy() * 0
        qv = g["spike_qv"].to_numpy()
        close = g["entry"].to_numpy() if "entry" in g else None
        for i in range(len(g)):
            t = ts[i]
            for win, lab in ((3, "3d"), (7, "7d"), (14, "14d")):
                pass
            m3 = (ts >= t - 3 * 86_400_000) & (ts < t)
            m7 = (ts >= t - 7 * 86_400_000) & (ts < t)
            m14 = (ts >= t - 14 * 86_400_000) & (ts < t)
            rec = g.iloc[i].to_dict()
            rec["n_spikes_3d"] = int(m3.sum())
            rec["n_spikes_7d"] = int(m7.sum())
            rec["n_spikes_14d"] = int(m14.sum())
            if m7.any():
                first_ts = ts[m7][0]
                rec["spike_span_d"] = (t - first_ts) / 86_400_000
                rec["spikes_per_day"] = m7.sum() / max(rec["spike_span_d"], 0.5)
                # volume trend across the cluster
                qv7 = qv[m7]
                rec["vol_trend"] = float(qv[i] / np.median(qv7)) if len(qv7) else np.nan
                if close is not None and len(close[m7]):
                    p0 = close[m7][0]
                    rec["ret_since_first_spike"] = (float(close[i] / p0 - 1.0)
                                                    if p0 > 0 else np.nan)
                    hi = float(np.max(close[m7]))
                    rec["dip_from_cluster_high"] = (float(close[i] / hi - 1.0)
                                                    if hi > 0 else np.nan)
                else:
                    rec["ret_since_first_spike"] = np.nan
                    rec["dip_from_cluster_high"] = np.nan
            else:
                rec["spike_span_d"] = 0.0
                rec["spikes_per_day"] = 0.0
                rec["vol_trend"] = np.nan
                rec["ret_since_first_spike"] = np.nan
                rec["dip_from_cluster_high"] = np.nan
            out.append(rec)
    df = pd.DataFrame(out)
    # "spiking a lot but going nowhere" — the low-value-while-spiking condition
    df["price_flat_while_spiking"] = np.where(
        df["n_spikes_7d"] >= 2,
        -df["ret_since_first_spike"].abs(), np.nan)
    return df


def add_excess(df: pd.DataFrame) -> pd.DataFrame:
    """Label net of BTC over the same window — isolates coin-specific moves."""
    btc = klines.load("um", "BTCUSDT")
    if btc.empty:
        df["btc_fwd"] = 0.0
        df["excess_peak"] = df.get("peak", np.nan)
        return df
    TS = btc["ts"].to_numpy(); C = btc["close"].to_numpy()
    H = 7 * 1440
    vals = []
    for t in df["ts"].to_numpy():
        i = int(np.searchsorted(TS, t)); e = i + 1
        if e + H >= len(C):
            vals.append(np.nan); continue
        vals.append(C[e + H - 1] / C[e] - 1.0)
    df["btc_fwd"] = vals
    if "peak" in df:
        df["excess_peak"] = df["peak"] - df["btc_fwd"]
        df["pumped_excess"] = (df["excess_peak"] >= 0.50).astype(int)
    return df


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", default="data/ml_dataset_20pct_7d.parquet")
    ap.add_argument("--out", default="data/ml_dataset_seq.parquet")
    args = ap.parse_args()

    df = pd.read_parquet(args.data)
    print(f"{len(df):,} labelled rows in")
    df = build(df)
    df = add_excess(df)
    df.to_parquet(args.out, index=False)

    new = ["n_spikes_3d", "n_spikes_7d", "n_spikes_14d", "spike_span_d",
           "spikes_per_day", "vol_trend", "ret_since_first_spike",
           "dip_from_cluster_high", "price_flat_while_spiking"]
    print(f"added {len(new)} sequence features\n")
    print("does the CLUSTER pattern separate pumps?  (raw label)")
    print("%-26s %8s %10s %10s" % ("bucket", "n", "pump%", "vs base"))
    base = df["pumped"].mean() * 100
    for lo, hi, lab in ((0, 0, "0 prior spikes in 7d"),
                        (1, 1, "1 prior spike"),
                        (2, 3, "2-3 prior spikes"),
                        (4, 99, "4+ prior spikes (the pattern)")):
        m = (df["n_spikes_7d"] >= lo) & (df["n_spikes_7d"] <= hi)
        if m.sum() < 50:
            continue
        p = df.loc[m, "pumped"].mean() * 100
        print("%-26s %8d %9.1f%% %+9.1fpp" % (lab, m.sum(), p, p - base))
    print(f"\nbase rate {base:.1f}%")

    if "pumped_excess" in df:
        be = df["pumped_excess"].mean() * 100
        print(f"\nEXCESS-of-BTC label: base {be:.1f}% "
              f"(raw {base:.1f}%) — how much of the raw rate was market beta")
    print(f"\n-> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
