#!/usr/bin/env python3
"""
Single-symbol case study: what happened around the volume spikes, and did a
pump follow?

    python analyze_pump.py --symbol BLESSUSDT --start 2025-09-23 --end 2025-10-20
    python analyze_pump.py --symbol WIFUSDT --download --days 120

Produces a text report plus PNG charts in out/charts/.

The charts mark every spike on the price series and measure, for each one, what
price did over the following hours and days. Read it as a narrative of one
symbol — not as evidence. A single symbol has a sample size of one no matter how
many spikes it contains, because they all share the same token, the same
listing, and the same news cycle. Use study_pump_conditions.py to test whether a
pattern seen here generalises.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from vss import klines                                    # noqa: E402
from vss.config import OUT_DIR                            # noqa: E402

CHART_DIR = OUT_DIR / "charts"


# ── data ────────────────────────────────────────────────────────────────────

def load(symbol: str, market: str, start: str | None, end: str | None) -> pd.DataFrame:
    df = klines.load(market, symbol)
    if df.empty:
        sys.exit(f"no data for {symbol} on {market}. "
                 f"run with --download, or: python vss.py download "
                 f"--market {market} --symbols {symbol} --days 120")
    df = df.copy()
    df["dt"] = pd.to_datetime(df["ts"], unit="ms", utc=True)
    df = df.set_index("dt").sort_index()
    if start:
        df = df[df.index >= pd.Timestamp(start, tz="UTC")]
    if end:
        df = df[df.index <= pd.Timestamp(end, tz="UTC") + timedelta(days=1)]
    if df.empty:
        sys.exit(f"{symbol}: no bars inside {start} .. {end}")
    return df


def resample(df: pd.DataFrame, rule: str) -> pd.DataFrame:
    if rule in ("1min", "1m"):
        return df
    return df.resample(rule).agg(
        open=("open", "first"), high=("high", "max"), low=("low", "min"),
        close=("close", "last"), volume=("volume", "sum"),
        quote_volume=("quote_volume", "sum"), trades=("trades", "sum"),
        taker_buy_quote=("taker_buy_quote", "sum"),
    ).dropna(subset=["close"])


# ── spikes ──────────────────────────────────────────────────────────────────

def find_spikes(df: pd.DataFrame, ma_window: int, thr_prev: float,
                thr_ma: float, cooldown: int) -> pd.DataFrame:
    """Both-legs spike detection on closed bars; baselines exclude the bar itself."""
    v = df["quote_volume"].astype(float)
    prev = v.shift(1)
    base = v.shift(1).rolling(ma_window, min_periods=ma_window).mean()

    out = df.copy()
    out["prev_ratio"] = v / prev.where(prev > 0)
    out["ma_ratio"] = v / base.where(base > 0)
    out["base_ma"] = base
    qv = out["quote_volume"].astype(float)
    out["taker_buy_share"] = out["taker_buy_quote"].astype(float) / qv.where(qv > 0)
    out["ret_bar"] = out["close"] / out["open"] - 1.0

    hit = ((out["prev_ratio"] >= thr_prev) & (out["ma_ratio"] >= thr_ma)).fillna(False)
    idx = np.flatnonzero(hit.to_numpy())

    kept, last = [], -(10 ** 9)
    for i in idx:
        if i - last >= cooldown:
            kept.append(i)
            last = i
    return out.iloc[kept]


def forward_stats(df: pd.DataFrame, spikes: pd.DataFrame,
                  horizons_min=(60, 240, 1440, 4320, 10080)) -> pd.DataFrame:
    """For each spike: max/min/close price reached over each forward horizon."""
    high = df["high"].to_numpy(float)
    low = df["low"].to_numpy(float)
    close = df["close"].to_numpy(float)
    open_ = df["open"].to_numpy(float)
    pos = {ts: i for i, ts in enumerate(df.index)}
    n = len(df)

    rows = []
    for ts, ev in spikes.iterrows():
        i = pos.get(ts)
        if i is None or i + 1 >= n:
            continue
        entry = open_[i + 1]                       # honest: next bar's open
        rec = {
            "dt": ts, "entry": entry,
            "prev_ratio": ev["prev_ratio"], "ma_ratio": ev["ma_ratio"],
            "spike_qv": ev["quote_volume"], "base_ma": ev["base_ma"],
            "taker_buy_share": ev["taker_buy_share"], "ret_bar": ev["ret_bar"],
        }
        for h in horizons_min:
            j = min(i + 1 + h, n)
            seg_h, seg_l = high[i + 1:j], low[i + 1:j]
            if len(seg_h) == 0:
                rec[f"max_{h}"] = rec[f"min_{h}"] = rec[f"ret_{h}"] = np.nan
                continue
            rec[f"max_{h}"] = seg_h.max() / entry - 1.0
            rec[f"min_{h}"] = seg_l.min() / entry - 1.0
            rec[f"ret_{h}"] = close[j - 1] / entry - 1.0
        rows.append(rec)
    return pd.DataFrame(rows)


# ── charts ──────────────────────────────────────────────────────────────────

def chart_overview(df: pd.DataFrame, spikes: pd.DataFrame, symbol: str,
                   tf_label: str, path: Path) -> None:
    """Price (log) with spike markers, plus the dollar-volume series beneath."""
    fig, (ax, axv) = plt.subplots(
        2, 1, figsize=(15, 8), sharex=True,
        gridspec_kw={"height_ratios": [3, 1], "hspace": 0.08},
    )

    ax.plot(df.index, df["close"], lw=0.9, color="#2b6cb0", label="close")
    ax.set_yscale("log")
    ax.set_ylabel("price (log)")
    ax.set_title(f"{symbol} — {tf_label} volume spikes and what followed", loc="left")

    if not spikes.empty:
        sizes = np.clip(spikes["ma_ratio"].to_numpy(float) * 4, 20, 400)
        ax.scatter(spikes.index, spikes["close"], s=sizes, marker="v",
                   color="#e53e3e", zorder=5, alpha=0.85,
                   label=f"spike (n={len(spikes)}, size ∝ ma_ratio)")

    lo_i = df["low"].idxmin()
    hi_i = df.loc[lo_i:, "high"].idxmax() if lo_i in df.index else df["high"].idxmax()
    lo, hi = df["low"].min(), df.loc[lo_i:, "high"].max()
    if lo > 0 and hi / lo > 1.5:
        ax.annotate(
            f"{hi/lo:.1f}x\n{lo:.6g} → {hi:.6g}",
            xy=(hi_i, hi), xytext=(-70, -30), textcoords="offset points",
            fontsize=10, color="#276749", fontweight="bold",
            arrowprops=dict(arrowstyle="->", color="#276749", lw=1.2),
        )
        ax.scatter([lo_i, hi_i], [lo, hi], s=60, color="#276749", zorder=6)
    ax.legend(loc="upper left", fontsize=9)
    ax.grid(alpha=0.25)

    axv.fill_between(df.index, df["quote_volume"], color="#718096", lw=0)
    axv.set_ylabel("$ volume")
    axv.set_yscale("log")
    axv.grid(alpha=0.25)
    axv.xaxis.set_major_formatter(mdates.DateFormatter("%m-%d"))
    fig.autofmt_xdate()

    fig.savefig(path, dpi=130, bbox_inches="tight")
    plt.close(fig)


def chart_forward(fw: pd.DataFrame, symbol: str, path: Path) -> None:
    """Per-spike forward outcome: best case up, worst case down, and where it closed."""
    if fw.empty:
        return
    horizons = [c for c in fw.columns if c.startswith("max_")]
    hs = sorted(int(c.split("_")[1]) for c in horizons)

    fig, axes = plt.subplots(1, 2, figsize=(15, 5.5))

    ax = axes[0]
    x = np.arange(len(fw))
    for h, color in zip(hs, plt.cm.viridis(np.linspace(0, 0.85, len(hs)))):
        ax.plot(x, fw[f"max_{h}"] * 100, marker="o", ms=4, lw=1.2,
                color=color, label=_h_label(h))
    ax.axhline(0, color="#444", lw=0.8)
    ax.set_xticks(x)
    ax.set_xticklabels([d.strftime("%m-%d %H:%M") for d in fw["dt"]],
                       rotation=60, ha="right", fontsize=8)
    ax.set_ylabel("best gain after spike (%)")
    ax.set_title(f"{symbol} — upside reached after each spike", loc="left")
    ax.legend(fontsize=8)
    ax.grid(alpha=0.25)

    ax = axes[1]
    w = 0.35
    ax.bar(x - w / 2, fw[f"max_{hs[-1]}"] * 100, w, color="#38a169", label="best")
    ax.bar(x + w / 2, fw[f"min_{hs[-1]}"] * 100, w, color="#e53e3e", label="worst")
    ax.plot(x, fw[f"ret_{hs[-1]}"] * 100, "ko", ms=5, label="close")
    ax.axhline(0, color="#444", lw=0.8)
    ax.set_xticks(x)
    ax.set_xticklabels([d.strftime("%m-%d %H:%M") for d in fw["dt"]],
                       rotation=60, ha="right", fontsize=8)
    ax.set_ylabel(f"% over {_h_label(hs[-1])}")
    ax.set_title("best vs worst vs where it actually closed", loc="left")
    ax.legend(fontsize=8)
    ax.grid(alpha=0.25)

    fig.tight_layout()
    fig.savefig(path, dpi=130, bbox_inches="tight")
    plt.close(fig)


def _h_label(minutes: int) -> str:
    if minutes < 60:
        return f"{minutes}m"
    if minutes < 1440:
        return f"{minutes // 60}h"
    return f"{minutes // 1440}d"


# ── report ──────────────────────────────────────────────────────────────────

def report(symbol: str, df: pd.DataFrame, per_tf: dict, fw: pd.DataFrame,
           thr_prev: float, thr_ma: float, ma_window: int) -> None:
    px = df["close"]
    lo_i, hi_i = df["low"].idxmin(), df["high"].idxmax()
    print(f"\n{'=' * 74}\n{symbol}  {df.index[0]:%Y-%m-%d} .. {df.index[-1]:%Y-%m-%d}"
          f"   ({len(df):,} 1m bars)\n{'=' * 74}")
    print(f"  price   {px.iloc[0]:.6g} → {px.iloc[-1]:.6g}"
          f"   low {df['low'].min():.6g} ({lo_i:%m-%d})"
          f"   high {df['high'].max():.6g} ({hi_i:%m-%d})")
    if df["low"].min() > 0:
        run = df.loc[lo_i:, "high"].max() / df["low"].min()
        print(f"  biggest run from the low: {run:.2f}x")
    print(f"  median $vol/min ${df['quote_volume'].median():,.0f}"
          f"   daily ${df['quote_volume'].sum() / max(len(df) / 1440, 1):,.0f}")

    print(f"\n  spike rule: prev_ratio ≥ {thr_prev:g} AND ma_ratio ≥ {thr_ma:g} "
          f"(MA window {ma_window})")
    for tf, sp in per_tf.items():
        if sp.empty:
            print(f"    {tf:>3}: none")
            continue
        print(f"    {tf:>3}: {len(sp)} spike(s), "
              f"max prev {sp['prev_ratio'].max():.1f}x, max ma {sp['ma_ratio'].max():.1f}x")

    if fw.empty:
        print("\n  no spikes with enough forward data to measure.")
        return

    print(f"\n  what followed each spike (entry = next bar open, no costs):")
    hs = sorted(int(c.split('_')[1]) for c in fw.columns if c.startswith("max_"))
    head = "    " + f"{'spike':<17}{'ma_x':>7}{'$vol':>12}{'buy%':>6}"
    head += "".join(f"{'best ' + _h_label(h):>12}" for h in hs)
    print(head)
    for _, r in fw.iterrows():
        line = (f"    {r['dt']:%m-%d %H:%M}    {r['ma_ratio']:>6.1f}"
                f"{r['spike_qv']:>12,.0f}{r['taker_buy_share'] * 100:>5.0f}%")
        line += "".join(f"{r[f'max_{h}'] * 100:>11.1f}%" for h in hs)
        print(line)

    print(f"\n  summary over {len(fw)} spikes:")
    for h in hs:
        mx, rt = fw[f"max_{h}"], fw[f"ret_{h}"]
        print(f"    {_h_label(h):>4}: best {mx.mean() * 100:+6.1f}% avg / "
              f"{mx.max() * 100:+7.1f}% max   |   close {rt.mean() * 100:+6.1f}% avg, "
              f"{(rt > 0).mean() * 100:.0f}% positive")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbol", required=True)
    ap.add_argument("--market", default="um", choices=["um", "spot"])
    ap.add_argument("--start")
    ap.add_argument("--end")
    ap.add_argument("--download", action="store_true",
                    help="fetch history first (uses --days)")
    ap.add_argument("--days", type=int, default=120)
    ap.add_argument("--timeframes", default="1m,5m")
    ap.add_argument("--ma-window", type=int, default=20)
    ap.add_argument("--prev-ratio", type=float, default=10.0)
    ap.add_argument("--ma-ratio", type=float, default=10.0)
    ap.add_argument("--cooldown", type=int, default=30, help="bars between spikes")
    args = ap.parse_args()

    if args.download:
        import asyncio
        from datetime import date
        end = date.today() - timedelta(days=1)
        print(f"downloading {args.symbol} …")
        asyncio.run(klines.download_many(
            args.market, [args.symbol], end - timedelta(days=args.days), end))
        asyncio.run(klines.update_tail(args.market, [args.symbol]))

    df = load(args.symbol, args.market, args.start, args.end)
    CHART_DIR.mkdir(parents=True, exist_ok=True)

    rule_map = {"1m": "1min", "3m": "3min", "5m": "5min",
                "15m": "15min", "1h": "1h"}
    tfs = [t.strip() for t in args.timeframes.split(",") if t.strip()]

    per_tf, fw_main = {}, pd.DataFrame()
    for i, tf in enumerate(tfs):
        rule = rule_map.get(tf, tf)
        d = resample(df, rule)
        sp = find_spikes(d, args.ma_window, args.prev_ratio,
                         args.ma_ratio, args.cooldown)
        per_tf[tf] = sp

        bars_per_min = {"1min": 1, "3min": 3, "5min": 5, "15min": 15, "1h": 60}[rule]
        horizons = tuple(max(h // bars_per_min, 1)
                         for h in (60, 240, 1440, 4320, 10080))
        fw = forward_stats(d, sp, horizons)
        if not fw.empty:
            fw = fw.rename(columns={
                c: c.replace(f"_{h}", f"_{h * bars_per_min}")
                for c in fw.columns for h in horizons if c.endswith(f"_{h}")
            })
        if i == 0:
            fw_main = fw

        tag = f"{args.symbol}_{tf}"
        chart_overview(d, sp, args.symbol, tf, CHART_DIR / f"{tag}_overview.png")
        if not fw.empty:
            chart_forward(fw, f"{args.symbol} ({tf})", CHART_DIR / f"{tag}_forward.png")

    report(args.symbol, df, per_tf, fw_main,
           args.prev_ratio, args.ma_ratio, args.ma_window)
    print(f"\n  charts -> {CHART_DIR}/{args.symbol}_*.png")
    return 0


if __name__ == "__main__":
    sys.exit(main())
