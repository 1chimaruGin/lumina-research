"""Tests for live/ops.py: snapshot -> restore round trip, shutdown flush into the stores."""
from __future__ import annotations

import sys
import types
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from live import ops                                           # noqa: E402
from live.common import COLS, MIN, Bars, VenueBars, now_ms     # noqa: E402
from live.engine import binance_flush                          # noqa: E402
from vss import klines                                         # noqa: E402


class Det:
    def __init__(self, venue, symbols):
        self.symbols = symbols
        self.bars = Bars() if venue == "binance" else VenueBars(venue)


class Eng:
    def __init__(self, detectors):
        self.detectors = detectors


class Sink:
    def __init__(self):
        self.flushed = 0

    def flush(self):
        self.flushed += 1


def row(ts, px=1.0, n=9):
    r = (ts, px, px * 1.01, px * 0.99, px, 100.0, 100.0 * px, 5.0, 50.0)
    return r[:n]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(ops, "TAIL_DIR", tmp_path / "tail")
    monkeypatch.setattr(klines, "store_path", lambda market, sym: tmp_path / market / f"{sym}-1m.parquet")
    monkeypatch.setattr(VenueBars, "path", lambda self, sym: tmp_path / self.venue / f"{sym}-1m.parquet")
    t0 = now_ms() // MIN * MIN - 10 * MIN
    eng = Eng({"binance": Det("binance", ["AAAUSDT", "BBBUSDT"]), "bybit": Det("bybit", ["AAAUSDT"])})
    for k in range(8):
        eng.detectors["binance"].bars.add("AAAUSDT", row(t0 + k * MIN, 2.0))
        eng.detectors["binance"].bars.add("BBBUSDT", row(t0 + k * MIN, 3.0))
        eng.detectors["bybit"].bars.add("AAAUSDT", row(t0 + k * MIN, 2.0, n=7))   # 7-col venue rows
    return eng, t0


def test_snapshot_restore_round_trip(env):
    eng, t0 = env
    n = ops.snapshot_tails(eng)
    assert n == {"binance": 16, "bybit": 8}
    assert (ops.TAIL_DIR / "binance.parquet").exists() and (ops.TAIL_DIR / "bybit.parquet").exists()
    fresh = Eng({"binance": Det("binance", ["AAAUSDT", "BBBUSDT"]), "bybit": Det("bybit", ["AAAUSDT"])})
    got = ops.restore_tails(fresh)
    assert got == {"binance": 16, "bybit": 8}
    a = fresh.detectors["binance"].bars.get("AAAUSDT", t0, t0 + 10 * MIN)
    assert len(a) == 8 and list(a.columns) == COLS and a.close.iloc[0] == 2.0
    b = fresh.detectors["bybit"].bars.get("AAAUSDT", t0, t0 + 10 * MIN)
    assert len(b) == 8 and b.trades.isna().all()                # venue rows carry NaN trade fields


def test_restore_skips_unknown_symbols_and_old_rows(env):
    eng, t0 = env
    eng.detectors["binance"].bars.add("ZZZUSDT", row(t0, 1.0))                  # not in the fresh universe
    eng.detectors["binance"].bars.add("AAAUSDT", row(t0 - 5 * 86_400_000, 1.0))  # five days old
    ops.snapshot_tails(eng)
    fresh = Eng({"binance": Det("binance", ["AAAUSDT", "BBBUSDT"])})
    got = ops.restore_tails(fresh)
    assert got == {"binance": 16}
    assert "ZZZUSDT" not in fresh.detectors["binance"].bars.tail


def test_restore_without_snapshot_is_a_noop(env):
    eng, _ = env
    assert ops.restore_tails(Eng({"okx": Det("okx", ["X"])})) == {}


def test_flush_all_writes_stores_and_empties_tails(env):
    eng, t0 = env
    sink = Sink()
    out = ops.flush_all(eng, types.SimpleNamespace(sink=sink))
    assert out == {"binance": 2, "bybit": 1} and sink.flushed == 1
    for sym, px in (("AAAUSDT", 2.0), ("BBBUSDT", 3.0)):
        d = pd.read_parquet(klines.store_path("um", sym))
        assert len(d) == 8 and float(d.close.iloc[-1]) == px and int(d.ts.iloc[-1]) == t0 + 7 * MIN
    v = pd.read_parquet(eng.detectors["bybit"].bars.path("AAAUSDT"))
    assert len(v) == 8
    assert all(not eng.detectors[k].bars.tail.get("AAAUSDT") for k in ("binance", "bybit"))
    # the store is now the source of truth: get() still returns the bars
    assert len(eng.detectors["binance"].bars.get("AAAUSDT", t0, t0 + 10 * MIN)) == 8
    # and the post-flush snapshot is empty, not stale
    assert len(pd.read_parquet(ops.TAIL_DIR / "binance.parquet")) == 0


def test_flush_all_keeps_the_current_minute(env):
    eng, _ = env
    cur = now_ms() // MIN * MIN
    eng.detectors["binance"].bars.add("AAAUSDT", row(cur, 9.0))
    ops.flush_all(eng)
    assert eng.detectors["binance"].bars.tail["AAAUSDT"] == {cur: row(cur, 9.0)}


def test_binance_flush_default_cut_is_yesterday(env):
    eng, t0 = env
    assert binance_flush(eng.detectors["binance"]) == 0          # nothing older than yesterday 00:00
    assert len(eng.detectors["binance"].bars.tail["AAAUSDT"]) == 8


def test_flush_survives_one_broken_venue(env, monkeypatch):
    eng, _ = env
    monkeypatch.setattr(eng.detectors["bybit"].bars, "flush", lambda cut: (_ for _ in ()).throw(RuntimeError("disk")))
    out = ops.flush_all(eng)
    assert out == {"binance": 2}                                 # binance still written
