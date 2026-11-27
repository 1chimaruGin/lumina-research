"""
Crowded-taker tag for a live alert (RESEARCH.md §4.15-4.16, tracked forward, not traded).

crowded = mean taker buy/sell volume ratio of the 12 five-minute rows that CLOSED
before the spike bar opened is above THRESH. A Binance metrics row stamped t covers
[t, t+5 min) (checked against minute bars), so the last usable row is stamped
<= spike_ts - 5 min, exactly as research/selection/positioning.py computes
`pos_taker_1h`. THRESH = 80th percentile of that value over pool spikes (>= 0.85)
through Sep 2026.

Live source: GET /futures/data/takerlongshortRatio?period=5m (public; keeps 30 days),
the same numbers as the data.binance.vision archive to ~1e-4.
"""
from __future__ import annotations

import json
import urllib.parse
import urllib.request

import numpy as np

THRESH = 1.4003
VERSION = "crowd-v1/taker1h>1.4003"
ROW, HOUR = 5*60_000, 3_600_000
URL = "https://fapi.binance.com/futures/data/takerlongshortRatio"


def taker_1h(stamps: np.ndarray, ratios: np.ndarray, spike_ts: int) -> tuple[float, int]:
    """(mean ratio, rows used) over rows stamped in (t0 - 1h, t0], t0 = last stamp <= spike_ts - 5 min
    and within 10 min of it; (nan, 0) when there is no such row."""
    o = np.argsort(stamps); t = np.asarray(stamps)[o]; r = np.asarray(ratios, float)[o]
    j0 = np.searchsorted(t, spike_ts - ROW, side="right") - 1
    if j0 < 0 or (spike_ts - ROW) - t[j0] > 2*ROW:
        return float("nan"), 0
    a = np.searchsorted(t, t[j0] - HOUR, side="right")
    w = r[a:j0+1]
    return (float(np.nanmean(w)), int(len(w))) if len(w) else (float("nan"), 0)


def fetch(symbol: str, spike_ts: int) -> tuple[np.ndarray, np.ndarray]:
    q = {"symbol": symbol, "period": "5m", "startTime": spike_ts - 2*HOUR, "endTime": spike_ts, "limit": 500}
    with urllib.request.urlopen(URL + "?" + urllib.parse.urlencode(q), timeout=20) as resp:
        rows = json.load(resp)
    return (np.array([int(x["timestamp"]) for x in rows], dtype=np.int64),
            np.array([float(x["buySellRatio"]) for x in rows], dtype=float))


def tag(symbol: str, spike_ts: int) -> dict | None:
    """The tag for one alert, or None when the rows are not published yet / not available."""
    t, r = fetch(symbol, spike_ts)
    v, n = taker_1h(t, r, spike_ts)
    if n < 10:                                     # an hour is 12 rows; allow one or two missing
        return None
    return {"taker_1h": v, "n_rows": n, "crowded": int(v > THRESH), "thresh": THRESH, "version": VERSION}
