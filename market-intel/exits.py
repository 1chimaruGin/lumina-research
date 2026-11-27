#!/usr/bin/env python3
"""
Exit rules simulated on the actual minute paths.

Every function takes the (N, T, 3) array of high/low/close as ratios to the entry
price and returns one net return per trade. Two conventions are held throughout,
both chosen to avoid flattering the result:

  * Within a bar the order of its high and its low is unknown. Where a stop and a
    target could both have triggered in the same minute, the STOP is taken.
  * A trailing stop is measured against the running high of bars STRICTLY BEFORE
    the current one, so no bar is allowed to both set the high and be sold at a
    retracement from that same high.
"""

from __future__ import annotations

import numpy as np

BIG = 10**9


def _lev(sl, n):
    """A stop may be one number for every trade or one number per trade."""
    a = np.asarray(sl, dtype=float)
    return np.full(n, float(a)) if a.ndim == 0 else a


def _first(cond):
    """Index of the first True per row, or BIG where there is none."""
    any_ = cond.any(axis=1)
    idx = np.argmax(cond, axis=1)
    return np.where(any_, idx, BIG)


def fixed(A, sl=0.05, tp=None, cost=0.0012):
    """Hard stop, optional take-profit, otherwise the last close."""
    H, L, C = A[:, :, 0], A[:, :, 1], A[:, :, 2]
    s = _lev(sl, len(A))
    i_sl = _first(L <= (1 - s)[:, None])
    i_tp = _first(H >= 1 + tp) if tp else np.full(len(A), BIG)
    last = np.nanmax(np.where(np.isfinite(C), np.arange(C.shape[1]), -1), axis=1)
    out = C[np.arange(len(C)), last.astype(int)] - 1.0
    # A trade that triggered neither has i_sl == i_tp == BIG, and "i_sl <= i_tp"
    # is then True -- which would stop out every trade that was never stopped.
    # Both branches must require the index to be real.
    if tp:
        out = np.where((i_tp < BIG) & (i_tp < i_sl), tp, out)
    out = np.where((i_sl < BIG) & (i_sl <= i_tp), -s, out)
    return out - cost


def trail(A, sl=0.05, arm=0.0, width=0.10, cost=0.0012, cap=None):
    """Hard stop at -sl; once the run-up clears `arm`, a `width` trailing stop.

    The running high is shifted one bar so that a minute cannot simultaneously
    make the high and be filled on the way down from it.
    """
    H, L, C = A[:, :, 0], A[:, :, 1], A[:, :, 2]
    N, T = H.shape
    run = np.fmax.accumulate(np.nan_to_num(H, nan=-np.inf), axis=1)
    run = np.concatenate([np.full((N, 1), 1.0), run[:, :-1]], axis=1)
    armed = run >= 1 + arm
    level = run*(1 - width)
    s = _lev(sl, N)
    hit_tr = armed & (L <= level) & np.isfinite(L)
    i_tr = _first(hit_tr)
    i_sl = _first(L <= (1 - s)[:, None])
    i_cp = _first(H >= 1 + cap) if cap else np.full(N, BIG)

    last = np.nanmax(np.where(np.isfinite(C), np.arange(T), -1), axis=1).astype(int)
    out = C[np.arange(N), last] - 1.0                      # nothing triggered
    r = np.arange(N)
    # resolve in order: whichever index is smallest wins, stop breaks ties
    first = np.minimum(np.minimum(i_tr, i_sl), i_cp)
    take_tr = (i_tr == first) & (i_tr < BIG)
    out = np.where(take_tr, level[r, np.where(i_tr < BIG, i_tr, 0)] - 1.0, out)
    out = np.where((i_cp == first) & (i_cp < BIG), cap if cap else out, out)
    out = np.where((i_sl == first) & (i_sl < BIG), -s, out)
    return np.maximum(out, -s) - cost


def peak(A, sl=0.05, cost=0.0012):
    """The ceiling: stopped if the low breaks -sl before the high, else the high."""
    H, L = A[:, :, 0], A[:, :, 1]
    s = _lev(sl, len(A))
    i_sl = _first(L <= (1 - s)[:, None])
    i_pk = np.nanargmax(H, axis=1)
    top = np.nanmax(H, axis=1) - 1.0
    return np.where(i_sl <= i_pk, -s, top) - cost


def timed(A, minutes, sl=0.05, cost=0.0012):
    """Hard stop, otherwise out at a fixed number of minutes."""
    H, L, C = A[:, :, 0], A[:, :, 1], A[:, :, 2]
    s = _lev(sl, len(A))
    i_sl = _first(L <= (1 - s)[:, None])
    j = min(minutes, C.shape[1]) - 1
    held = C[:, j]
    bad = ~np.isfinite(held)
    if bad.any():
        last = np.nanmax(np.where(np.isfinite(C), np.arange(C.shape[1]), -1),
                         axis=1).astype(int)
        held = np.where(bad, C[np.arange(len(C)), last], held)
    return np.where(i_sl <= j, -s, held - 1.0) - cost
