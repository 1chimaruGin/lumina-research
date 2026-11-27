"""
Model features for ONE spike, from that symbol's recent minute bars.

This must produce the same numbers as features.py + prespike.py did for the
training rows, or the model's live calls mean something different from the
backtest. It is tested against prespike50.csv (see live/test_featurize.py);
change nothing here without re-running that test.

Input: a DataFrame of consecutive 1-minute bars for one symbol with columns
ts, open, high, low, close, volume, quote_volume, trades, taker_buy_quote,
ending at (or containing) the spike bar, with at least 31 days of history.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

DAY = 1440
LOOKBACK = 7*24*60
MA_N = 10


# Enough bars for the one-hour windows. Everything longer (24h range, 7d high,
# 30d return and best day) is built with min_periods and simply comes back NaN
# when the history is short, which the tree models handle. The gate used to be a
# flat 30 days, which left young tokens and thin venues -- Hyperliquid keeps
# only ~3.5 days -- with no score at all.
MIN_BARS = 61


def short_history(d: pd.DataFrame, i: int) -> bool:
    """True when this spike is scored on less than the full 30 days."""
    return i < 30*DAY


def per_symbol(d: pd.DataFrame, i: int, first_ts: int, has_spot: bool) -> dict | None:
    """Features of the spike at row i of d, or None if history is too short."""
    ts = d["ts"].to_numpy()
    if i < MIN_BARS or i >= len(d):
        return None
    O = d["open"].to_numpy(float); HI = d["high"].to_numpy(float)
    LO = d["low"].to_numpy(float); CL = d["close"].to_numpy(float)
    v = d["volume"].to_numpy(float)
    qv = d["quote_volume"].to_numpy(float)
    trd = d["trades"].to_numpy(float)
    tb = d["taker_buy_quote"].to_numpy(float)

    s = pd.Series(v)
    prev = s.shift(1).to_numpy()
    ma = s.shift(1).rolling(MA_N, min_periods=MA_N).mean().to_numpy()
    with np.errstate(divide="ignore", invalid="ignore"):
        lr = np.diff(np.log(np.where(CL > 0, CL, np.nan)), prepend=np.nan)
    lrs = pd.Series(lr)
    vol60 = lrs.rolling(60, min_periods=30).std().to_numpy()
    tr = np.maximum(HI - LO, np.maximum(np.abs(HI - np.roll(CL, 1)),
                                         np.abs(LO - np.roll(CL, 1))))
    atr60 = pd.Series(tr).rolling(60, min_periods=30).mean().to_numpy()
    hi24 = pd.Series(HI).rolling(1440, min_periods=240).max().to_numpy()
    lo24 = pd.Series(LO).rolling(1440, min_periods=240).min().to_numpy()
    hi7d = pd.Series(HI).rolling(LOOKBACK, min_periods=1440).max().to_numpy()
    qv60 = pd.Series(qv).rolling(60, min_periods=30).sum().to_numpy()

    so, sh, sl_, sc = O[i], HI[i], LO[i], CL[i]
    if so <= 0:
        return None
    p = i - 1
    vol = vol60[p] if np.isfinite(vol60[p]) and vol60[p] > 0 else np.nan
    atr = atr60[p]/CL[p] if np.isfinite(atr60[p]) and CL[p] > 0 else np.nan
    rr = hi24[p] - lo24[p]
    rng = (sh - sl_)/so

    def back(m):
        j = i - m
        return (CL[p]/CL[j] - 1.0) if j >= 0 and CL[j] > 0 else np.nan

    cq = np.concatenate([[0], np.cumsum(qv)])
    ctr = np.concatenate([[0], np.cumsum(trd)])
    t60 = ctr[i] - ctr[i-60]
    day = d.assign(_d=d["ts"]//86_400_000).groupby("_d").agg(
        o=("open", "first"), h=("high", "max"))
    dgain = (day.h/day.o - 1).to_numpy()
    dday = day.index.to_numpy()
    today = int(ts[i])//86_400_000
    m30 = (dday < today) & (dday >= today - 30)

    return {
        "r5": float(v[i]/prev[i]) if prev[i] > 0 else np.nan,
        "r1": float(v[i]/ma[i]) if ma[i] > 0 else np.nan,
        "qv": float(qv[i]),
        "s_hi": sh/so - 1.0, "s_lo": sl_/so - 1.0, "s_cl": sc/so - 1.0,
        "s_rng": rng, "s_body": (sc - so)/so,
        "s_upw": (sh - max(so, sc))/so, "s_dnw": (min(so, sc) - sl_)/so,
        "s_close_pos": (sc - sl_)/(sh - sl_) if sh > sl_ else 0.5,
        "z_cl": (sc/so - 1.0)/vol if vol == vol else np.nan,
        "z_rng": rng/vol if vol == vol else np.nan,
        "z_rng_atr": rng/atr if atr == atr and atr > 0 else np.nan,
        "vol60": vol, "atr60": atr,
        "m5": back(5), "m15": back(15), "m60": back(60), "m240": back(240),
        "pos24": ((CL[p] - lo24[p])/rr) if rr > 0 else np.nan,
        "from_hi7": (CL[p]/hi7d[p] - 1.0) if hi7d[p] > 0 else np.nan,
        "qv60_prev": float(qv60[p]),
        "qv_share": float(qv[i]/qv60[p]) if qv60[p] > 0 else np.nan,
        "best_day_30d": float(np.nanmax(dgain[m30])) if m30.any() else np.nan,
        "trade_usd_spike": qv[i]/trd[i] if trd[i] > 0 else np.nan,
        "trades_ratio": trd[i]/(t60/60) if t60 > 0 else np.nan,
        "buy_share_spike": tb[i]/qv[i] if qv[i] > 0 else np.nan,
        "ret_30d": (CL[p]/CL[i-30*DAY] - 1.0
                    if i >= 30*DAY and CL[i-30*DAY] > 0 else np.nan),
        "log_price": np.log10(CL[p]),
        "age_days": (int(ts[i]) - int(first_ts))/86_400_000,
        "has_spot": float(has_spot),
        "am": abs(sc/so - 1.0),
    }


def market(spike_ts: int, pool_ts: np.ndarray, symbol: str, pool_sym: np.ndarray,
           last_spike_ts: int | None) -> dict:
    """Features that depend on OTHER qualifying spikes (the whole 50x pool).

    pool_ts / pool_sym: every qualifying spike known so far, including this one
    and any others in the same minute. Mirrors features.py and recall.load().
    """
    ts = int(spike_ts)
    day0 = ts//86_400_000*86_400_000
    order = np.argsort(pool_ts, kind="stable")
    pts, psym = pool_ts[order], pool_sym[order]
    # features.py: sofar = cumcount within the UTC date in time order (ties by
    # original order); mkt60 = spikes in [ts-60m, ts); n_today = cumcount+1 per
    # (date, symbol)
    # sofar: qualifying spikes earlier that UTC day, strictly before this minute.
    # The training table ordered same-minute spikes arbitrarily; both training
    # (live/model.py) and live now use this one deterministic definition.
    return {
        "sofar": float(((pts >= day0) & (pts < ts)).sum()),
        "mkt60": float(((pts >= ts - 3_600_000) & (pts < ts)).sum()),
        "n_today": float(((pts >= day0) & (pts <= ts) & (psym == symbol)).sum()),
        "same_min": float((pts == ts).sum()),
        "same_5min": float(((pts >= ts - 300_000) & (pts <= ts)).sum()),
        "since_last": (float((ts - last_spike_ts)//60_000) if last_spike_ts else -1.0),
        "hour": float(pd.Timestamp(ts, unit="ms").hour),
        "dow": float(pd.Timestamp(ts, unit="ms").dayofweek),
    }
