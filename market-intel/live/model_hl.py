"""
The hyperliquid shadow model: scores hyperliquid spikes beside the pooled model
without touching any decision.

    python -m live.model_hl            # builds live/models/hl_<YYYY-MM>.joblib

Why it is a shadow and not a replacement. Measured against the pooled model on
identical rows with a day-level bootstrap (research/venues/train_hyperliquid.py),
it did not win: pooled ranked BETTER (AUC 0.671 vs 0.594) and no EV comparison
cleared zero -- +3.33pp [-0.24, +6.81] at 2/day, gone by 4/day. 2,143 rows over
32 days, of which a walk-forward can only reach 1,124. That is not enough to
settle it either way, so this runs alongside and accumulates fresh evidence.

It also trains on an impoverished feature set, which is the real finding here:
trade_usd_spike, trades_ratio and buy_share_spike are computed from binance
kline fields (featurize.py:105) and arrive 0% populated on every other venue;
ret_30d arrives 2% on hyperliquid because its coins were added late. Four of 41
inputs are blank. Features below 50% coverage are dropped rather than fed in as
constant NaN -- an all-NaN column also breaks the binner outright.

Objective matches production's size model (v3-q90): quantile regression at the
90th percentile of log1p(peak), which ranks the UPSIDE of the distribution
rather than its middle.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from live.model import MODELS, PARAMS                          # noqa: E402

VENUE = "hyperliquid"
QUANTILE = 0.90
MIN_COVERAGE = 0.5          # a feature below this is dropped, not fed as NaN
MIN_ROWS = 600
VERSION = "hl-shadow-v1"


def ensure_columns(c) -> None:
    """`create table if not exists` will not add columns to a database that
    already exists, so the shadow columns are migrated in the same way
    calib.py migrates its own."""
    have = {r[1] for r in c.execute("pragma table_info(spikes)")}
    for col in ("score_hl", "pct_hl"):
        if col not in have:
            c.execute(f"alter table spikes add column {col} real")
    c.commit()


def rows(db: Path, before: str | None = None) -> pd.DataFrame:
    """Finished hyperliquid spikes with their stored feature vector."""
    c = sqlite3.connect(db)
    d = pd.read_sql(
        "select symbol, ts, date, features, max_gain from spikes "
        "where venue = ? and final = 1 and max_gain is not null "
        "and features is not null", c, params=(VENUE,))
    c.close()
    if before:
        d = d[d.date < before]
    if d.empty:
        return d
    F = pd.DataFrame([json.loads(x) for x in d.features])
    d = pd.concat([d.drop(columns=["features"]).reset_index(drop=True),
                   F.reset_index(drop=True)], axis=1)
    return d.loc[:, ~d.columns.duplicated()].sort_values("ts")


def build(month: str, db: Path | None = None) -> dict | None:
    """Train on every hyperliquid row before `month`. Returns None if there is
    not enough history yet, which is the expected answer early on."""
    db = db or HERE / "live.db"
    d = rows(db, before=f"{month}-01")
    if len(d) < MIN_ROWS:
        print(f"only {len(d)} rows before {month}; need {MIN_ROWS}")
        return None

    meta = ("symbol", "ts", "date", "max_gain")
    feats, dead = [], {}
    for c in d.columns:
        if c in meta:
            continue
        cov = float(d[c].notna().mean())
        if cov >= MIN_COVERAGE:
            feats.append(c)
        else:
            dead[c] = round(cov, 4)

    X = d[feats].astype(float)
    y = np.log1p(d.max_gain.clip(lower=0))
    m = HistGradientBoostingRegressor(loss="quantile", quantile=QUANTILE, **PARAMS)
    m.fit(X, y)
    dist = np.sort(m.predict(X))          # for the percentile shown beside it

    info = {"month": month, "venue": VENUE, "version": VERSION,
            "features": feats, "dropped": dead, "n": int(len(d)),
            "quantile": QUANTILE, "base_rate": float((d.max_gain >= 0.10).mean()),
            "days": int(d.date.nunique())}
    MODELS.mkdir(exist_ok=True)
    joblib.dump({"model": m, "dist": dist, **info}, MODELS / f"hl_{month}.joblib")
    (MODELS / f"hl_{month}.json").write_text(json.dumps(info, indent=1))
    print(f"hl_{month}: {len(d)} rows / {info['days']} days, {len(feats)} features")
    print(f"  dropped (coverage < {MIN_COVERAGE:.0%}): "
          f"{', '.join(f'{k} {v:.0%}' for k, v in dead.items()) or 'none'}")
    return info


def main() -> int:
    """Builds the artifact for THIS month, which is what engine.hl_for asks for
    when it scores a spike today -- hl_<M> is trained only on rows before M, so
    every score it produces is genuinely out of sample. Also builds next month
    ahead of time so no live spike ever pays for a fit inline."""
    month = sys.argv[1] if len(sys.argv) > 1 else pd.Timestamp.utcnow().strftime("%Y-%m")
    built = build(month)
    nxt = (pd.Timestamp(f"{month}-01") + pd.offsets.MonthBegin(1)).strftime("%Y-%m")
    build(nxt)
    return 0 if built else 1


if __name__ == "__main__":
    raise SystemExit(main())
