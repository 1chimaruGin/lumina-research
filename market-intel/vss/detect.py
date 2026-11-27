"""
Spike feature engineering + event detection.

Everything here operates on CLOSED candles and every baseline is built from
`shift(1)` windows, so a row's features never contain information from the row
itself or from the future. That is the difference between this and the live
`strategy.py` scanner, which reads the in-progress candle and therefore
repaints and cannot be backtested.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from .config import DetectConfig

EPS = 1e-12


def add_features(df: pd.DataFrame, cfg: DetectConfig) -> pd.DataFrame:
    """Attach spike features to a single symbol's 1m frame."""
    if df.empty:
        return df

    out = df.copy().reset_index(drop=True)
    v = out["quote_volume"] if cfg.vol_col == "quote" else out["volume"]
    v = v.astype(float)
    out["v"] = v

    prev = v.shift(1)
    base_ma = v.shift(1).rolling(cfg.ma_window, min_periods=cfg.ma_window).mean()
    base_sd = v.shift(1).rolling(cfg.ma_window, min_periods=cfg.ma_window).std(ddof=0)
    base_med = v.shift(1).rolling(cfg.ma_window, min_periods=cfg.ma_window).median()

    out["prev_ratio"] = v / prev.where(prev > EPS)
    out["ma_ratio"] = v / base_ma.where(base_ma > EPS)
    out["z"] = (v - base_ma) / base_sd.where(base_sd > EPS)
    out["base_ma"] = base_ma
    out["base_med"] = base_med

    # trade-count spike: real accumulation shows up in prints, not just size
    n = out["trades"].astype(float)
    n_ma = n.shift(1).rolling(cfg.ma_window, min_periods=cfg.ma_window).mean()
    out["trades_ratio"] = n / n_ma.where(n_ma > EPS)

    # who lifted the offer — the directional read on the spike
    qv = out["quote_volume"].astype(float)
    out["taker_buy_share"] = (out["taker_buy_quote"].astype(float)
                              / qv.where(qv > EPS))

    o, h, l, c = (out[k].astype(float) for k in ("open", "high", "low", "close"))
    out["ret_spike"] = c / o.where(o > EPS) - 1.0
    out["range_pct"] = (h - l) / o.where(o > EPS)
    out["close_pos"] = (c - l) / (h - l).where((h - l) > EPS)  # 1 = closed on the high

    # was it already running before the spike? (chasing a move already made)
    pm = cfg.pre_move_bars
    out["pre_move"] = c.shift(1) / c.shift(pm + 1).where(c.shift(pm + 1) > EPS) - 1.0

    # how exceptional is this bar over a full day of history
    day = v.shift(1).rolling(1440, min_periods=120)
    out["vol_pctile_1d"] = (v - day.max()) / day.max().where(day.max() > EPS)

    dt = pd.to_datetime(out["ts"], unit="ms", utc=True)
    out["dt"] = dt
    out["hour"] = dt.dt.hour
    out["dow"] = dt.dt.dayofweek
    return out


def _spike_mask(f: pd.DataFrame, cfg: DetectConfig) -> pd.Series:
    m = pd.Series(True, index=f.index)

    if cfg.prev_ratio_min > 0:
        m &= f["prev_ratio"] >= cfg.prev_ratio_min
    if cfg.ma_ratio_min > 0:
        m &= f["ma_ratio"] >= cfg.ma_ratio_min
    if cfg.z_min > 0:
        m &= f["z"] >= cfg.z_min
    if cfg.trades_ratio_min > 0:
        m &= f["trades_ratio"] >= cfg.trades_ratio_min

    # The floor that `strategy.py` is missing: in a dead pair a $0.10 -> $10
    # bar is a "100x spike" that nobody can trade.
    if cfg.min_spike_quote_vol > 0:
        m &= f["quote_volume"].astype(float) >= cfg.min_spike_quote_vol
    if cfg.min_base_quote_vol > 0:
        m &= f["base_ma"] >= cfg.min_base_quote_vol
    if cfg.max_pre_move < 1.0:
        m &= f["pre_move"].abs() <= cfg.max_pre_move
    if cfg.require_close_gt_open:
        m &= f["close"].astype(float) >= f["open"].astype(float)

    return m.fillna(False)


def _apply_cooldown(idx: np.ndarray, cooldown: int) -> np.ndarray:
    """Keep the first detection, then suppress everything within `cooldown` bars."""
    if cooldown <= 0 or idx.size == 0:
        return idx
    kept, last = [], -(10**9)
    for i in idx:
        if i - last >= cooldown:
            kept.append(i)
            last = i
    return np.asarray(kept, dtype=np.int64)


EVENT_COLS = [
    "symbol", "ts", "dt", "bar", "open", "high", "low", "close",
    "quote_volume", "base_ma", "base_med", "prev_ratio", "ma_ratio", "z",
    "trades_ratio", "taker_buy_share", "ret_spike", "range_pct", "close_pos",
    "pre_move", "hour", "dow",
]


def detect_symbol(df: pd.DataFrame, symbol: str, cfg: DetectConfig) -> pd.DataFrame:
    """Return one row per spike event for a single symbol."""
    f = add_features(df, cfg)
    if f.empty:
        return pd.DataFrame(columns=EVENT_COLS)

    mask = _spike_mask(f, cfg)
    idx = _apply_cooldown(np.flatnonzero(mask.to_numpy()), cfg.cooldown_bars)
    if idx.size == 0:
        return pd.DataFrame(columns=EVENT_COLS)

    ev = f.iloc[idx].copy()
    ev["symbol"] = symbol
    ev["bar"] = idx
    return ev[EVENT_COLS].reset_index(drop=True)


def detect_all(frames: dict[str, pd.DataFrame], cfg: DetectConfig) -> pd.DataFrame:
    """Detect across a {symbol: frame} map and return one sorted event table."""
    parts = [detect_symbol(df, sym, cfg) for sym, df in frames.items() if not df.empty]
    parts = [p for p in parts if not p.empty]
    if not parts:
        return pd.DataFrame(columns=EVENT_COLS)
    return (pd.concat(parts, ignore_index=True)
              .sort_values("ts")
              .reset_index(drop=True))


# ── live-side helper ────────────────────────────────────────────────────────

def live_ratios(closed_vols: list[float], cur_vol: float, ma_window: int) -> dict:
    """
    Ratios for the in-progress candle in the live scanner.

    `closed_vols` is the trailing window of CLOSED bar volumes, oldest first.
    Mirrors the offline definition exactly so live alerts and backtest events
    describe the same object.
    """
    if not closed_vols:
        return {"prev_ratio": 0.0, "ma_ratio": 0.0, "z": 0.0, "base_ma": 0.0}

    prev = closed_vols[-1]
    window = closed_vols[-ma_window:]
    ma = sum(window) / len(window)
    sd = float(np.std(window)) if len(window) > 1 else 0.0
    return {
        "prev_ratio": cur_vol / prev if prev > EPS else 0.0,
        "ma_ratio": cur_vol / ma if ma > EPS else 0.0,
        "z": (cur_vol - ma) / sd if sd > EPS else 0.0,
        "base_ma": ma,
    }
