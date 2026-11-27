"""
Bar-by-bar trade simulation.

Rules that keep this honest:
  * Entry is the next bar's open (or the spike close, if you explicitly ask for
    the optimistic bound). Never a price that depends on the future.
  * Inside a bar we do not know the path, so the STOP is always assumed to hit
    first when both stop and target sit inside the same bar's range.
  * Costs are taker fee both sides plus square-root market impact scaled by the
    trade's participation in that bar's dollar volume. In a $500/min book a
    $200 order is 40% of the flow — that is where these edges usually die, so
    the model must charge for it.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from .config import CostConfig, ExitConfig

BPS = 1e-4


# ── costs ───────────────────────────────────────────────────────────────────

def slippage_frac(notional: float, bar_quote_vol: float, cost: CostConfig) -> float:
    """Square-root impact, floored and capped."""
    if bar_quote_vol <= 0:
        return cost.slip_cap_bps * BPS
    participation = notional / bar_quote_vol
    frac = cost.slip_k * np.sqrt(max(participation, 0.0))
    return float(np.clip(frac, cost.slip_floor_bps * BPS, cost.slip_cap_bps * BPS))


def _side_for(ev: pd.Series, mode: str) -> int:
    """+1 long, -1 short."""
    if mode == "long":
        return 1
    if mode == "short":
        return -1

    # "rule"   — follow the aggressor (momentum read)
    # "contra" — fade the aggressor. On this universe the research says the
    #            taker-buy share is a *contrarian* signal: a buy-driven spike
    #            gives back more than it keeps. See README.
    buy_share = ev.get("taker_buy_share", np.nan)
    close_pos = ev.get("close_pos", np.nan)
    score = 0.0
    if np.isfinite(buy_share):
        score += buy_share - 0.5
    if np.isfinite(close_pos):
        score += (close_pos - 0.5) * 0.5
    side = 1 if score >= 0 else -1
    return -side if mode == "contra" else side


# ── single trade ────────────────────────────────────────────────────────────

def simulate_trade(
    df: pd.DataFrame,
    bar: int,
    side: int,
    ex: ExitConfig,
    cost: CostConfig,
) -> dict | None:
    n = len(df)
    entry_bar = bar + 1
    if entry_bar >= n:
        return None

    op = df["open"].to_numpy(dtype=float)
    hi = df["high"].to_numpy(dtype=float)
    lo = df["low"].to_numpy(dtype=float)
    cl = df["close"].to_numpy(dtype=float)
    qv = df["quote_volume"].to_numpy(dtype=float)

    raw_entry = cl[bar] if ex.entry == "spike_close" else op[entry_bar]
    if not np.isfinite(raw_entry) or raw_entry <= 0:
        return None

    slip_in = slippage_frac(cost.notional_usd, qv[bar], cost)
    entry_px = raw_entry * (1 + side * slip_in)

    tp_px = entry_px * (1 + side * ex.tp_pct) if ex.tp_pct > 0 else None
    sl_px = entry_px * (1 - side * ex.sl_pct) if ex.sl_pct > 0 else None

    peak = entry_px          # best price reached, in the trade's favour
    trail_armed = ex.trail_arm_pct <= 0
    exit_px, exit_bar, reason = None, None, "timeout"
    last = min(entry_bar + ex.max_hold_bars - 1, n - 1)

    for i in range(entry_bar, last + 1):
        bar_hi, bar_lo = hi[i], lo[i]

        # trailing stop level, recomputed from the running peak
        trail_px = None
        if ex.trail_pct > 0:
            fav = (peak / entry_px - 1.0) * side
            if not trail_armed and fav >= ex.trail_arm_pct:
                trail_armed = True
            if trail_armed:
                trail_px = peak * (1 - side * ex.trail_pct)

        # stops first — conservative intrabar ordering.
        # For a long both stops sit below price, so the tighter (higher) one
        # binds; mirrored for a short.
        levels = [x for x in (sl_px, trail_px) if x is not None]
        stop_level = (max(levels) if side > 0 else min(levels)) if levels else None

        if stop_level is not None:
            hit = bar_lo <= stop_level if side > 0 else bar_hi >= stop_level
            if hit:
                # gap through the stop: fill at the open, not at the level
                gapped = (op[i] < stop_level) if side > 0 else (op[i] > stop_level)
                exit_px = op[i] if gapped else stop_level
                exit_bar, reason = i, ("trail" if (trail_px is not None and
                                                   stop_level == trail_px) else "sl")
                break

        if tp_px is not None:
            hit = bar_hi >= tp_px if side > 0 else bar_lo <= tp_px
            if hit:
                exit_px, exit_bar, reason = tp_px, i, "tp"
                break

        peak = max(peak, bar_hi) if side > 0 else min(peak, bar_lo)

    if exit_px is None:
        exit_bar = last
        exit_px = cl[last]
        reason = "timeout"

    slip_out = slippage_frac(cost.notional_usd, qv[exit_bar], cost)
    exit_fill = exit_px * (1 - side * slip_out)

    gross = side * (exit_fill / entry_px - 1.0)
    fees = 2 * cost.taker_fee_bps * BPS
    net = gross - fees

    return {
        "side": side,
        "entry_bar": entry_bar,
        "exit_bar": exit_bar,
        "hold_bars": exit_bar - entry_bar + 1,
        "entry_price": entry_px,
        "exit_price": exit_fill,
        "gross_ret": gross,
        "net_ret": net,
        "pnl_usd": net * cost.notional_usd,
        "slip_in_bps": slip_in / BPS,
        "slip_out_bps": slip_out / BPS,
        "fees_bps": fees / BPS,
        "reason": reason,
    }


# ── portfolio ───────────────────────────────────────────────────────────────

def run(
    events: pd.DataFrame,
    frames: dict[str, pd.DataFrame],
    ex: ExitConfig,
    cost: CostConfig,
    max_concurrent: int = 0,
) -> pd.DataFrame:
    """Simulate every event. `max_concurrent>0` caps simultaneous positions."""
    if events.empty:
        return pd.DataFrame()

    ev = events.sort_values("ts").reset_index(drop=True)
    open_until: list[int] = []      # exit timestamps of live positions
    trades: list[dict] = []

    for _, row in ev.iterrows():
        sym = row["symbol"]
        df = frames.get(sym)
        if df is None or df.empty:
            continue
        ts = int(row["ts"])

        if max_concurrent > 0:
            open_until = [t for t in open_until if t > ts]
            if len(open_until) >= max_concurrent:
                continue

        side = _side_for(row, ex.side)
        res = simulate_trade(df, int(row["bar"]), side, ex, cost)
        if res is None:
            continue

        res.update({
            "symbol": sym,
            "ts": ts,
            "dt": pd.to_datetime(ts, unit="ms", utc=True),
            "ma_ratio": row.get("ma_ratio"),
            "prev_ratio": row.get("prev_ratio"),
            "spike_quote_vol": row.get("quote_volume"),
            "base_ma": row.get("base_ma"),
            "taker_buy_share": row.get("taker_buy_share"),
            "hour": row.get("hour"),
        })
        trades.append(res)
        if max_concurrent > 0:
            open_until.append(int(df["ts"].iat[res["exit_bar"]]))

    return pd.DataFrame(trades)


# ── stats ───────────────────────────────────────────────────────────────────

def summarise(trades: pd.DataFrame, label: str = "") -> dict:
    if trades is None or trades.empty:
        return {"label": label, "n": 0}

    r = trades["net_ret"].to_numpy(dtype=float)
    pnl = trades["pnl_usd"].to_numpy(dtype=float)
    cum = np.cumsum(pnl)
    dd = float(np.max(np.maximum.accumulate(cum) - cum)) if len(cum) else 0.0

    days = max((trades["dt"].max() - trades["dt"].min()).total_seconds() / 86400, 1.0)
    wins, losses = pnl[pnl > 0], pnl[pnl < 0]

    # concentration: how much of the P&L is one symbol?
    by_sym = trades.groupby("symbol")["pnl_usd"].sum().sort_values(ascending=False)
    top_share = float(by_sym.iloc[0] / pnl.sum()) if pnl.sum() != 0 and len(by_sym) else np.nan

    return {
        "label": label,
        "n": int(len(trades)),
        "days": round(days, 1),
        "trades_per_day": round(len(trades) / days, 2),
        "win_rate": round(float((r > 0).mean()), 4),
        "avg_ret": round(float(r.mean()), 5),
        "median_ret": round(float(np.median(r)), 5),
        "total_pnl": round(float(pnl.sum()), 2),
        "pnl_per_day": round(float(pnl.sum() / days), 2),
        "pnl_per_trade": round(float(pnl.mean()), 3),
        "profit_factor": round(float(wins.sum() / abs(losses.sum())), 3)
        if len(losses) and losses.sum() != 0 else np.nan,
        "max_dd_usd": round(dd, 2),
        "avg_hold_bars": round(float(trades["hold_bars"].mean()), 1),
        "avg_slip_bps": round(float((trades["slip_in_bps"] + trades["slip_out_bps"]).mean()), 1),
        "top_symbol": by_sym.index[0] if len(by_sym) else None,
        "top_symbol_pnl_share": round(top_share, 3) if np.isfinite(top_share) else np.nan,
        "n_symbols": int(trades["symbol"].nunique()),
        **{f"exit_{k}": int(v) for k, v in trades["reason"].value_counts().items()},
    }


def equity_curve(trades: pd.DataFrame) -> pd.DataFrame:
    """Daily P&L and cumulative equity."""
    if trades.empty:
        return pd.DataFrame(columns=["date", "pnl", "cum_pnl", "n"])
    t = trades.copy()
    t["date"] = t["dt"].dt.date
    g = t.groupby("date").agg(pnl=("pnl_usd", "sum"), n=("pnl_usd", "size")).reset_index()
    g["cum_pnl"] = g["pnl"].cumsum()
    return g
