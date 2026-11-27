"""agent_summary(): the shadow page's numbers from an agent_log fixture, including the derived bracket+cut arm."""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from live.common import now_ms                                 # noqa: E402
from live.server import agent_summary                          # noqa: E402


class Eng:
    def __init__(self, db):
        self.db = db


def mk(rows, tags=()):
    db = sqlite3.connect(":memory:", check_same_thread=False)
    db.execute("create table agent_log(spike_id text, symbol text, spike_ts integer, t integer, action text, p_stop real, "
               "ret_now real, level real, realized real, theta real, model text, at integer)")
    db.executemany("insert into agent_log(spike_id, symbol, spike_ts, t, action, realized, theta, model, at) values (?,?,?,?,?,?,?,?,?)", rows)
    db.execute("create table agent_tags(spike_id text primary key, symbol text, spike_ts integer, taker_1h real, n_rows integer, crowded integer, thresh real, version text, at integer)")
    db.executemany("insert into agent_tags(spike_id, crowded, taker_1h) values (?,?,?)", tags)
    db.commit()
    return Eng(db)


def test_empty_or_missing_table():
    assert agent_summary(Eng(sqlite3.connect(":memory:")))["entered"] == 0
    assert agent_summary(mk([]))["entered"] == 0


def test_arms_and_derived_bracket_plus_cut():
    t0 = now_ms() - 3 * 86_400_000
    rows = [
        # A: cut at 60 min at -3%, bracket stopped at 300 min (-15%), trail alone -15.1% at 400; no logged cutb (old row) -> derived = cut
        ("A", "AAAUSDT", t0, 0, "enter", None, 0.25, "m", 1), ("A", "AAAUSDT", t0, 60, "cut", -0.03, 0.25, "m", 2),
        ("A", "AAAUSDT", t0, 300, "bracket_ref", -0.1508, 0.25, "m", 3), ("A", "AAAUSDT", t0, 400, "trail_ref", -0.151, 0.25, "m", 3),
        # B: trail exit +8% after 900 min, bracket won at 200 (+15%), trail_ref = agent, logged cutb = bracket
        ("B", "BBBUSDT", t0 + 1, 0, "enter", None, 0.25, "m", 1), ("B", "BBBUSDT", t0 + 1, 900, "trail_exit", 0.08, 0.25, "m", 2),
        ("B", "BBBUSDT", t0 + 1, 200, "bracket_ref", 0.1492, 0.25, "m", 3), ("B", "BBBUSDT", t0 + 1, 900, "trail_ref", 0.08, 0.25, "m", 3),
        ("B", "BBBUSDT", t0 + 1, 200, "cutb_ref", 0.1492, 0.25, "m", 3),
        # C: agent left by the trail at 14; bracket+cut logged its own cut at 30 (-4%); bracket would have been -15%
        ("C", "CCCUSDT", t0 + 2, 0, "enter", None, 0.25, "m", 1), ("C", "CCCUSDT", t0 + 2, 14, "trail_exit", -0.035, 0.25, "m", 2),
        ("C", "CCCUSDT", t0 + 2, 500, "bracket_ref", -0.1508, 0.25, "m", 3), ("C", "CCCUSDT", t0 + 2, 14, "trail_ref", -0.035, 0.25, "m", 3),
        ("C", "CCCUSDT", t0 + 2, 30, "cutb_ref", -0.0408, 0.25, "m", 3),
        # D: agent closed, trail_ref not resolved yet -> closed but not compared
        ("D", "DDDUSDT", t0 + 3, 0, "enter", None, 0.25, "m", 1), ("D", "DDDUSDT", t0 + 3, 60, "cut", -0.02, 0.25, "m", 2),
        ("D", "DDDUSDT", t0 + 3, 100, "bracket_ref", 0.1492, 0.25, "m", 3),
        # E: still open; F: too old for the window
        ("E", "EEEUSDT", t0 + 4, 0, "enter", None, 0.25, "m", 1),
        ("F", "FFFUSDT", t0 - 60 * 86_400_000, 0, "enter", None, 0.25, "m", 1),
    ]
    a = agent_summary(mk(rows, tags=[("A", 1, 1.6), ("B", 0, 1.1)]), days=30)
    assert (a["entered"], a["closed"], a["open"], a["compared"]) == (5, 4, 1, 3)
    assert a["crowd"]["crowded"]["n"] == 1 and a["crowd"]["crowded"]["agent"] == pytest.approx(-0.03)
    assert a["crowd"]["normal"]["n"] == 1 and a["crowd"]["normal"]["cutb"] == pytest.approx(0.1492) and a["untagged"] == 1
    assert a["cutb_derived"] == 1
    assert a["agent"]["mean"] == pytest.approx((-0.03 + 0.08 - 0.035) / 3)
    assert a["bracket"]["mean"] == pytest.approx((-0.1508 + 0.1492 - 0.1508) / 3)
    assert a["trail"]["mean"] == pytest.approx((-0.151 + 0.08 - 0.035) / 3)
    assert a["cutb"]["mean"] == pytest.approx((-0.03 + 0.1492 - 0.0408) / 3)
    assert a["agent_vs_trail"]["pp"] == pytest.approx(a["agent"]["mean"] - a["trail"]["mean"])
    assert a["exits"] == {"cut": 2, "trail_exit": 2}
    assert a["rows"][0]["symbol"] == "DDDUSDT" and a["rows"][0]["trail"] is None
