"""
Parameter search with walk-forward validation.

An in-sample grid search over 200 combos will always produce a beautiful
equity curve — that curve is the search, not the edge. So the only number this
module reports as a result is the OOS one: parameters are chosen on the
training folds and scored on the fold that comes after them, never on data the
selection saw.
"""

from __future__ import annotations

import itertools
import logging
from dataclasses import replace

import numpy as np
import pandas as pd

from .backtest import run as bt_run
from .backtest import summarise
from .config import Config, CostConfig, DetectConfig, ExitConfig
from .detect import detect_all

log = logging.getLogger("vss.sweep")


def grid(spec: dict[str, list]) -> list[dict]:
    """Cartesian product of a {param: [values]} spec."""
    if not spec:
        return [{}]
    keys = list(spec)
    return [dict(zip(keys, combo)) for combo in itertools.product(*(spec[k] for k in keys))]


# Sensible defaults: coarse enough to finish, wide enough to be informative.
DEFAULT_DETECT_GRID = {
    "ma_ratio_min": [10.0, 25.0, 50.0],
    "min_spike_quote_vol": [25_000.0, 100_000.0],
}
DEFAULT_EXIT_GRID = {
    "side": ["long", "short"],
    "tp_pct": [0.04, 0.08],
    "sl_pct": [0.02, 0.04],
    "max_hold_bars": [15, 60],
}


def _score(stats: dict, objective: str) -> float:
    v = stats.get(objective)
    return float(v) if v is not None and np.isfinite(v) else -np.inf


def run_sweep(
    frames: dict[str, pd.DataFrame],
    base: Config,
    detect_grid: dict[str, list] | None = None,
    exit_grid: dict[str, list] | None = None,
    events_cache: dict[tuple, pd.DataFrame] | None = None,
    ts_range: tuple[int, int] | None = None,
    max_concurrent: int = 0,
) -> pd.DataFrame:
    """Full in-sample grid. Returns one row per (detect, exit) combo."""
    detect_grid = detect_grid if detect_grid is not None else DEFAULT_DETECT_GRID
    exit_grid = exit_grid if exit_grid is not None else DEFAULT_EXIT_GRID
    events_cache = events_cache if events_cache is not None else {}

    rows = []
    for d_params in grid(detect_grid):
        dcfg: DetectConfig = replace(base.detect, **d_params)
        key = tuple(sorted(d_params.items()))
        if key not in events_cache:
            events_cache[key] = detect_all(frames, dcfg)
        events = events_cache[key]
        if ts_range is not None:
            lo, hi = ts_range
            events = events[(events["ts"] >= lo) & (events["ts"] < hi)]
        if events.empty:
            continue

        for e_params in grid(exit_grid):
            ecfg: ExitConfig = replace(base.exit, **e_params)
            trades = bt_run(events, frames, ecfg, base.cost, max_concurrent=max_concurrent)
            stats = summarise(trades)
            rows.append({**d_params, **e_params, **stats})

    return pd.DataFrame(rows)


def _fold_bounds(events: pd.DataFrame, n_folds: int) -> list[tuple[int, int]]:
    lo, hi = int(events["ts"].min()), int(events["ts"].max()) + 1
    edges = np.linspace(lo, hi, n_folds + 1).astype(np.int64)
    return [(int(edges[i]), int(edges[i + 1])) for i in range(n_folds)]


def walk_forward(
    frames: dict[str, pd.DataFrame],
    base: Config,
    detect_grid: dict[str, list] | None = None,
    exit_grid: dict[str, list] | None = None,
    n_folds: int = 5,
    objective: str = "pnl_per_day",
    min_trades: int = 20,
    max_concurrent: int = 0,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """
    Expanding-window walk-forward.

    Fold k: choose params on folds [0..k-1], score on fold k.
    Returns (per-fold OOS results, aggregate OOS trades summary).
    """
    detect_grid = detect_grid if detect_grid is not None else DEFAULT_DETECT_GRID
    exit_grid = exit_grid if exit_grid is not None else DEFAULT_EXIT_GRID

    # detect once per detect-combo over the whole period, then slice by fold
    cache: dict[tuple, pd.DataFrame] = {}
    for d_params in grid(detect_grid):
        dcfg = replace(base.detect, **d_params)
        cache[tuple(sorted(d_params.items()))] = detect_all(frames, dcfg)

    all_events = pd.concat([e for e in cache.values() if not e.empty], ignore_index=True) \
        if any(not e.empty for e in cache.values()) else pd.DataFrame()
    if all_events.empty:
        return pd.DataFrame(), pd.DataFrame()

    bounds = _fold_bounds(all_events, n_folds)
    fold_rows, oos_trades = [], []

    for k in range(1, n_folds):
        train = (bounds[0][0], bounds[k][0])
        test = bounds[k]

        insample = run_sweep(frames, base, detect_grid, exit_grid,
                             events_cache=cache, ts_range=train,
                             max_concurrent=max_concurrent)
        insample = insample[insample["n"] >= min_trades]
        if insample.empty:
            log.warning("fold %d: no in-sample combo reached %d trades", k, min_trades)
            continue

        best = insample.loc[insample[objective].astype(float).idxmax()]
        d_params = {k2: best[k2] for k2 in detect_grid}
        e_params = {k2: best[k2] for k2 in exit_grid}

        dcfg = replace(base.detect, **d_params)
        ecfg = replace(base.exit, **e_params)
        key = tuple(sorted(d_params.items()))
        ev = cache.get(key, pd.DataFrame())
        ev = ev[(ev["ts"] >= test[0]) & (ev["ts"] < test[1])] if not ev.empty else ev
        trades = bt_run(ev, frames, ecfg, base.cost, max_concurrent=max_concurrent)
        stats = summarise(trades, label=f"fold{k}")

        fold_rows.append({
            "fold": k,
            "train_start": pd.to_datetime(train[0], unit="ms", utc=True),
            "test_start": pd.to_datetime(test[0], unit="ms", utc=True),
            "test_end": pd.to_datetime(test[1], unit="ms", utc=True),
            "is_score": float(best[objective]),
            "is_n": int(best["n"]),
            **d_params, **e_params,
            **{f"oos_{k2}": v for k2, v in stats.items() if k2 != "label"},
        })
        if not trades.empty:
            trades = trades.copy()
            trades["fold"] = k
            oos_trades.append(trades)

    folds = pd.DataFrame(fold_rows)
    oos = pd.concat(oos_trades, ignore_index=True) if oos_trades else pd.DataFrame()
    return folds, oos
