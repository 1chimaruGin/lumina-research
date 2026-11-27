"""live/crowd.py: the hour window and the alignment rule (a row stamped t covers [t, t+5 min))."""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from live.crowd import THRESH, taker_1h                       # noqa: E402

M5 = 300_000
S = 1_800_000_000_000                                         # a spike bar opening on a 5-min boundary


def rows(n_before=24, n_after=6, val=lambda k: 1.0 + 0.01*k):
    t = np.array([S + k*M5 for k in range(-n_before, n_after)], dtype=np.int64)
    return t, np.array([val(k) for k in range(-n_before, n_after)])


def test_uses_the_12_rows_that_closed_before_the_spike_bar():
    t, r = rows()
    v, n = taker_1h(t, r, S)
    # last usable row is stamped S-5m (covers [S-5m, S)); window = stamps S-60m+5m .. S-5m -> k = -12..-1
    assert n == 12 and abs(v - np.mean([1.0 + 0.01*k for k in range(-12, 0)])) < 1e-12


def test_spike_bar_mid_bucket_does_not_peek():
    t, r = rows(val=lambda k: 9.0 if k >= -0 else 1.0)       # rows stamped >= S are "spike" rows
    v, n = taker_1h(t, r, S + 2*60_000)                       # spike bar opens 2 min into the bucket stamped S
    assert v == 1.0 and n == 12                               # the bucket stamped S (contains the spike) is never used


def test_missing_rows_and_empty():
    t, r = rows(n_before=3, n_after=0)
    v, n = taker_1h(t, r, S)
    assert n == 3                                             # caller requires >= 10
    v, n = taker_1h(np.array([], dtype=np.int64), np.array([]), S)
    assert n == 0 and np.isnan(v)
    t, r = rows()
    v, n = taker_1h(t, r, S + 3*3_600_000)                    # nothing within 10 min before -> no tag
    assert n == 0


def test_threshold_is_the_recorded_one():
    assert THRESH == 1.4003
