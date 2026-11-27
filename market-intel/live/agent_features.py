"""
Checkpoint features for the position agent -- ONE definition shared by the
backtest trainer (research/agent/train_pstop.py) and the live shadow, so what
the model sees live is what it was trained on.

All price arrays are RELATIVE TO THE ENTRY PRICE (entry = mid of the bar after
the spike): hi/lo/cl[j] = price/entry - 1 for the j-th bar after entry. vol[j]
is the bar's quote volume relative to the spike bar's quote volume.

At checkpoint t (minutes after entry) the agent has seen bars 0..t-1.
"""
from __future__ import annotations

import numpy as np

CHECKPOINTS = (5, 15, 30, 60, 120, 240, 480, 720)
PATH = ["ret_now", "max_sf", "min_sf", "dd_peak", "min_since_peak", "p_r5", "p_r15",
        "above_share", "rng_sf", "vol5", "vol15", "t"]


def checkpoint_features(hi: np.ndarray, lo: np.ndarray, cl: np.ndarray, vol: np.ndarray, t: int) -> dict | None:
    """Path features at minute t, or None if the bar t-1 is missing."""
    k = t - 1
    if k < 0 or k >= len(cl) or np.isnan(cl[k]):
        return None
    hh, ll, ch = hi[:t], lo[:t], cl[:t]
    pk = int(np.nanargmax(hh))
    return {
        "ret_now": float(cl[k]),
        "max_sf": float(np.nanmax(hh)),
        "min_sf": float(np.nanmin(ll)),
        "dd_peak": float((1 + cl[k])/(1 + np.nanmax(hh)) - 1),
        "min_since_peak": float(t - 1 - pk),
        "p_r5": float(cl[k] - (cl[k-5] if t > 5 else 0.0)),
        "p_r15": float(cl[k] - (cl[k-15] if t > 15 else 0.0)),
        "above_share": float(np.nanmean(ch > 0)),
        "rng_sf": float(np.nanmax(hh) - np.nanmin(ll)),
        "vol5": float(np.nanmean(vol[max(0, t-5):t])),
        "vol15": float(np.nanmean(vol[max(0, t-15):t])),
        "t": float(t),
    }


def still_open(hi: np.ndarray, lo: np.ndarray, t: int, up: float = 0.15, dn: float = -0.15) -> bool:
    """Neither bracket level touched in bars 0..t-1."""
    return not (np.nanmax(hi[:t]) >= up or np.nanmin(lo[:t]) <= dn)


def trail_level(hi: np.ndarray, t: int, width: float = 0.15) -> float:
    """Trailing stop in force for bar t: peak over bars 0..t-1 (seeded at entry = 0) minus width."""
    peak = max(0.0, float(np.nanmax(hi[:t]))) if t > 0 else 0.0
    return peak - width
