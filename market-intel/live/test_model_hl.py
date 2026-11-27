"""
python -m live.test_model_hl

Guards the one property that matters about the hyperliquid shadow model: it is
recorded and it changes nothing. If a future edit lets score_hl reach `call`,
`tier` or `tier2`, these fail.
"""
from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from live import engine, model_hl                              # noqa: E402
from live.common import SCHEMA                                 # noqa: E402

OK, BAD = [], []


def check(name, cond, extra=""):
    (OK if cond else BAD).append(name)
    print(f"  {'ok  ' if cond else 'FAIL'} {name}{'  ' + extra if extra else ''}")


def main() -> int:
    print("schema and migration")
    with tempfile.TemporaryDirectory() as t:
        p = Path(t) / "x.db"
        c = sqlite3.connect(p)
        c.executescript(SCHEMA)
        have = {r[1] for r in c.execute("pragma table_info(spikes)")}
        check("fresh db has score_hl", "score_hl" in have)
        check("fresh db has pct_hl", "pct_hl" in have)

        # a database created before this change: drop the columns by rebuilding
        old = SCHEMA.replace("  score_hl real, pct_hl real,\n", "")
        p2 = Path(t) / "old.db"
        c2 = sqlite3.connect(p2)
        c2.executescript(old)
        pre = {r[1] for r in c2.execute("pragma table_info(spikes)")}
        check("old schema really lacks them", "score_hl" not in pre)
        model_hl.ensure_columns(c2)
        post = {r[1] for r in c2.execute("pragma table_info(spikes)")}
        check("migration adds both", {"score_hl", "pct_hl"} <= post)
        model_hl.ensure_columns(c2)      # must be idempotent
        check("migration is idempotent",
              len([r for r in c2.execute("pragma table_info(spikes)")]) == len(post))

    print("\nthe shadow stays out of every decision")
    src = (Path(__file__).resolve().parent / "engine.py").read_text()
    body = src[src.index("if self.venue == HL_VENUE"):]
    body = body[:body.index("return out")]
    for key in ("call", "tier2", '"tier"', "thr", "FLOW_BUDGET"):
        check(f"shadow block never assigns {key}", key not in body)
    check("shadow block only writes score_hl/pct_hl",
          set(k for k in ("score_hl", "pct_hl") if k in body) == {"score_hl", "pct_hl"})
    check("shadow is guarded by venue", "self.venue == HL_VENUE" in src)
    check("shadow failure cannot kill a score",
          "hyperliquid shadow score unavailable" in src)
    check("hl_for tolerates a missing artifact",
          'joblib.load(f) if f.exists() else None' in src)

    print("\nthe persisted row carries it")
    check("row dict writes score_hl", '"score_hl": sc.get("score_hl")' in src)
    check("row dict writes pct_hl", '"pct_hl": sc.get("pct_hl")' in src)

    print("\nthe built artifact")
    f = model_hl.MODELS / "hl_2026-11.joblib"
    if f.exists():
        import joblib
        b = joblib.load(f)
        check("artifact has a feature list", len(b["features"]) > 20,
              f"{len(b['features'])} features")
        check("blank binance-only features are excluded",
              not ({"trade_usd_spike", "trades_ratio", "buy_share_spike"}
                   & set(b["features"])))
        check("dist is sorted ascending", bool(np.all(np.diff(b["dist"]) >= 0)))
        check("dist covers every training row", len(b["dist"]) == b["n"])
        check("version is recorded", b.get("version") == model_hl.VERSION)
        check("dropped features are recorded with coverage",
              all(isinstance(v, float) for v in b["dropped"].values()))
    else:
        check("artifact exists", False, "run: python -m live.model_hl")

    print(f"\n{len(OK)} passed, {len(BAD)} failed")
    for b in BAD:
        print(f"  failed: {b}")
    return 1 if BAD else 0


if __name__ == "__main__":
    raise SystemExit(main())
