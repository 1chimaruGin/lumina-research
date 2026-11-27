"""
Forward-return labelling.

Entry is the OPEN of the bar *after* the spike bar closes. That is the honest
assumption for a close-confirmed signal: you learn the ratio when the candle
prints, you buy the next tick.

`spike_close` entry is offered only as an optimistic upper bound — it assumes
you filled at the exact close of the spike candle, which requires intrabar
detection (what the live WS scanner actually does). Never quote it as the
expected result.

MFE/MAE are diagnostics, not P&L. They are the best/worst price the trade ever
saw; no exit rule captures them. Use `backtest.py` for anything you plan to
trade.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

DEFAULT_HORIZONS = (1, 3, 5, 15, 30, 60, 240)


def _entry_price(df: pd.DataFrame, bar: int, mode: str) -> float:
    if mode == "spike_close":
        return float(df["close"].iat[bar])
    return float(df["open"].iat[bar + 1])


def label_events(
    events: pd.DataFrame,
    frames: dict[str, pd.DataFrame],
    horizons=DEFAULT_HORIZONS,
    entry: str = "next_open",
) -> pd.DataFrame:
    """Attach fwd_ret_/mfe_/mae_ columns for each horizon (in bars = minutes)."""
    if events.empty:
        return events

    hmax = max(horizons)
    rows: list[dict] = []

    for sym, grp in events.groupby("symbol", sort=False):
        df = frames.get(sym)
        if df is None or df.empty:
            continue
        high = df["high"].to_numpy(dtype=float)
        low = df["low"].to_numpy(dtype=float)
        close = df["close"].to_numpy(dtype=float)
        n = len(df)

        for _, ev in grp.iterrows():
            bar = int(ev["bar"])
            # need bar+1 (entry) plus the full horizon; otherwise the event is
            # censored and must be dropped, not zero-filled
            if bar + 1 + hmax >= n:
                continue
            entry_px = _entry_price(df, bar, entry)
            if not np.isfinite(entry_px) or entry_px <= 0:
                continue

            rec = ev.to_dict()
            rec["entry_price"] = entry_px
            for h in horizons:
                lo = bar + 1
                hi = bar + 1 + h            # exclusive
                rec[f"fwd_ret_{h}"] = close[hi - 1] / entry_px - 1.0
                rec[f"mfe_{h}"] = high[lo:hi].max() / entry_px - 1.0
                rec[f"mae_{h}"] = low[lo:hi].min() / entry_px - 1.0
            rows.append(rec)

    if not rows:
        return pd.DataFrame(columns=list(events.columns))
    return pd.DataFrame(rows)


def baseline_returns(
    frames: dict[str, pd.DataFrame],
    horizons=DEFAULT_HORIZONS,
    n_samples: int = 20_000,
    seed: int = 7,
) -> pd.DataFrame:
    """
    Unconditional forward returns from random bars in the same universe.

    Without this you cannot tell whether "spikes go up 0.4% in 15m" is an edge
    or just what these coins do all day.
    """
    rng = np.random.default_rng(seed)
    hmax = max(horizons)
    syms = [s for s, d in frames.items() if len(d) > hmax + 10]
    if not syms:
        return pd.DataFrame()

    per_sym = max(1, n_samples // len(syms))
    rows: list[dict] = []
    for sym in syms:
        df = frames[sym]
        high = df["high"].to_numpy(dtype=float)
        low = df["low"].to_numpy(dtype=float)
        close = df["close"].to_numpy(dtype=float)
        op = df["open"].to_numpy(dtype=float)
        n = len(df)
        picks = rng.integers(1, n - hmax - 2, size=min(per_sym, n - hmax - 3))
        for bar in picks:
            entry_px = op[bar + 1]
            if not np.isfinite(entry_px) or entry_px <= 0:
                continue
            rec = {"symbol": sym, "ts": int(df["ts"].iat[bar]), "bar": int(bar)}
            for h in horizons:
                lo, hi = bar + 1, bar + 1 + h
                rec[f"fwd_ret_{h}"] = close[hi - 1] / entry_px - 1.0
                rec[f"mfe_{h}"] = high[lo:hi].max() / entry_px - 1.0
                rec[f"mae_{h}"] = low[lo:hi].min() / entry_px - 1.0
            rows.append(rec)
    return pd.DataFrame(rows)
