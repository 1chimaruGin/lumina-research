#!/usr/bin/env python3
"""
Which conditions at spike time predict a PUMP afterwards?

    python study_pump_conditions.py
    python study_pump_conditions.py --pump 1.0 --horizon 4320 --min-symbols 8

For every volume spike across every downloaded symbol this measures a set of
conditions known AT the spike bar, then labels the spike by what price did
afterwards, and reports how much each condition moves the pump rate.

    pump = max(high) over the next `horizon` minutes >= entry * (1 + `pump`)

Method notes that decide whether the output means anything:

  * Every feature is computed from the spike bar and earlier bars only. Nothing
    uses a value that would not have been on screen at the moment of the spike.
  * The entry reference is the NEXT bar's open, so a spike you could not have
    acted on is not counted as a win.
  * Lift is reported against the base rate for the same universe and period.
    A condition that "pumps 40% of the time" is worthless if the base rate is
    also 40%.
  * `n_symbols` is printed for every bucket, and buckets carried by too few
    distinct symbols are flagged. One coin pumping 10x during the sample can
    otherwise light up whichever bucket it happens to fall into — this is the
    single most common way a study like this lies.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from vss import klines                                    # noqa: E402
from vss.config import OUT_DIR                            # noqa: E402

CHART_DIR = OUT_DIR / "charts"

# label -> (column, higher-is-more) used for the quintile report
FEATURES = {
    "ma_ratio": "spike size vs its own 20-bar baseline",
    "spike_qv": "dollar volume in the spike bar",
    "base_qv": "how liquid the pair normally is",
    "taker_buy_share": "share of the spike bought at the offer",
    "ret_bar": "the spike candle's own return",
    "close_pos": "where it closed in the bar's range (1 = on the high)",
    "spikes_prior_24h": "spikes already seen in the previous 24h (clustering)",
    "ret_prior_24h": "price change over the previous 24h",
    "drawdown_24h": "how far below the 24h high it sits (0 = at the high)",
    "range_from_low_7d": "position within the 7d range (0 = at the low)",
    "rvol_60": "realised volatility over the previous hour",
    "age_days": "days of history the pair has",
}


def build_events(symbol: str, market: str, ma_window: int, thr_prev: float,
                 thr_ma: float, cooldown: int, min_qv: float,
                 horizon: int, pump: float) -> pd.DataFrame:
    df = klines.load(market, symbol)
    if len(df) < ma_window + horizon + 100:
        return pd.DataFrame()

    v = df["quote_volume"].astype(float)
    o = df["open"].astype(float)
    h = df["high"].astype(float)
    l = df["low"].astype(float)
    c = df["close"].astype(float)

    prev = v.shift(1)
    base = v.shift(1).rolling(ma_window, min_periods=ma_window).mean()
    ma_ratio = v / base.where(base > 0)
    prev_ratio = v / prev.where(prev > 0)

    hit = ((prev_ratio >= thr_prev) & (ma_ratio >= thr_ma) & (v >= min_qv)).fillna(False)
    idx = np.flatnonzero(hit.to_numpy())
    if idx.size == 0:
        return pd.DataFrame()

    kept, last = [], -(10 ** 9)
    for i in idx:
        if i - last >= cooldown:
            kept.append(i)
            last = i
    idx = np.asarray(kept)

    # ── features known at the spike bar ────────────────────────────────────
    rng = (h - l).replace(0, np.nan)
    close_pos = ((c - l) / rng).fillna(0.5)
    taker = (df["taker_buy_quote"].astype(float) / v.where(v > 0)).fillna(0.5)
    ret_bar = (c / o.where(o > 0) - 1.0).fillna(0.0)

    ret_prior_24h = (c.shift(1) / c.shift(1441).where(c.shift(1441) > 0) - 1.0)
    high_24h = h.shift(1).rolling(1440, min_periods=60).max()
    drawdown_24h = (c / high_24h.where(high_24h > 0) - 1.0)
    low_7d = l.shift(1).rolling(10080, min_periods=1440).min()
    high_7d = h.shift(1).rolling(10080, min_periods=1440).max()
    span7 = (high_7d - low_7d).replace(0, np.nan)
    range_from_low_7d = ((c - low_7d) / span7)
    rvol_60 = np.log(c / c.shift(1)).rolling(60, min_periods=30).std().shift(1)

    # spikes already seen in the prior 24h — tests the "it spiked 4 times" idea
    prior = np.zeros(len(idx), dtype=int)
    ts = df["ts"].to_numpy()
    for k, i in enumerate(idx):
        prior[k] = int(((ts[idx] >= ts[i] - 86_400_000) & (ts[idx] < ts[i])).sum())

    n = len(df)
    hi_arr, o_arr = h.to_numpy(), o.to_numpy()
    rows = []
    for k, i in enumerate(idx):
        if i + 1 + horizon >= n:          # censored: no full forward window
            continue
        entry = o_arr[i + 1]
        if not np.isfinite(entry) or entry <= 0:
            continue
        fwd_max = hi_arr[i + 1:i + 1 + horizon].max() / entry - 1.0
        rows.append({
            "symbol": symbol,
            "ts": int(ts[i]),
            "dt": pd.to_datetime(ts[i], unit="ms", utc=True),
            "ma_ratio": ma_ratio.iat[i],
            "prev_ratio": prev_ratio.iat[i],
            "spike_qv": v.iat[i],
            "base_qv": base.iat[i],
            "taker_buy_share": taker.iat[i],
            "ret_bar": ret_bar.iat[i],
            "close_pos": close_pos.iat[i],
            "spikes_prior_24h": prior[k],
            "ret_prior_24h": ret_prior_24h.iat[i],
            "drawdown_24h": drawdown_24h.iat[i],
            "range_from_low_7d": range_from_low_7d.iat[i],
            "rvol_60": rvol_60.iat[i],
            "age_days": i / 1440.0,
            "fwd_max": fwd_max,
            "pumped": bool(fwd_max >= pump),
        })
    return pd.DataFrame(rows)


def bucket_table(ev: pd.DataFrame, col: str, q: int, base_rate: float,
                 min_symbols: int) -> pd.DataFrame:
    d = ev[[col, "pumped", "fwd_max", "symbol"]].replace([np.inf, -np.inf], np.nan).dropna()
    if len(d) < q * 10 or d[col].nunique() < q:
        return pd.DataFrame()
    try:
        d["bucket"] = pd.qcut(d[col], q, duplicates="drop")
    except ValueError:
        return pd.DataFrame()

    g = d.groupby("bucket", observed=True).agg(
        n=("pumped", "size"),
        pump_rate=("pumped", "mean"),
        med_fwd_max=("fwd_max", "median"),
        n_symbols=("symbol", "nunique"),
        top_symbol_share=("symbol", lambda s: s.value_counts(normalize=True).iloc[0]),
    ).reset_index()
    g["lift"] = g["pump_rate"] - base_rate
    # binomial SE on the bucket's own rate, for a rough is-this-real check
    g["se"] = np.sqrt(np.clip(g["pump_rate"] * (1 - g["pump_rate"]), 0, None) / g["n"])
    g["z"] = np.where(g["se"] > 0, g["lift"] / g["se"], np.nan)
    g["thin"] = g["n_symbols"] < min_symbols
    g["feature"] = col
    return g


def fmt(g: pd.DataFrame) -> str:
    lines = []
    for _, r in g.iterrows():
        flag = "  ⚠ thin" if r["thin"] else ""
        if abs(r["z"]) >= 2 and not r["thin"]:
            flag = "  ←" + ("+" if r["lift"] > 0 else "-")
        lines.append(
            f"    {str(r['bucket']):>28}  n={r['n']:>5}  "
            f"pump {r['pump_rate'] * 100:>5.1f}%  lift {r['lift'] * 100:>+6.1f}pp  "
            f"z={r['z']:>+5.1f}  med_max {r['med_fwd_max'] * 100:>+6.1f}%  "
            f"syms={r['n_symbols']:>3}{flag}"
        )
    return "\n".join(lines)


def chart(tables: dict[str, pd.DataFrame], base_rate: float, pump: float,
          horizon: int, path: Path) -> None:
    tables = {k: v for k, v in tables.items() if not v.empty}
    if not tables:
        return
    ncol = 3
    nrow = int(np.ceil(len(tables) / ncol))
    fig, axes = plt.subplots(nrow, ncol, figsize=(5.2 * ncol, 3.3 * nrow))
    axes = np.atleast_1d(axes).ravel()

    for ax, (col, g) in zip(axes, tables.items()):
        x = np.arange(len(g))
        colors = ["#a0aec0" if t else ("#38a169" if l > 0 else "#e53e3e")
                  for t, l in zip(g["thin"], g["lift"])]
        ax.bar(x, g["pump_rate"] * 100, color=colors)
        ax.axhline(base_rate * 100, color="#2d3748", ls="--", lw=1.2,
                   label=f"base {base_rate * 100:.1f}%")
        ax.set_xticks(x)
        ax.set_xticklabels([f"Q{i + 1}" for i in x], fontsize=8)
        ax.set_title(col, fontsize=10, loc="left")
        ax.set_ylabel("pump rate %", fontsize=8)
        ax.tick_params(labelsize=8)
        ax.legend(fontsize=7)
        ax.grid(alpha=0.2, axis="y")

    for ax in axes[len(tables):]:
        ax.axis("off")

    hrs = horizon / 60
    fig.suptitle(
        f"Pump rate by condition quintile   "
        f"(pump = +{pump * 100:.0f}% within {hrs:.0f}h)   "
        f"grey = too few distinct symbols to trust",
        fontsize=12,
    )
    fig.tight_layout(rect=[0, 0, 1, 0.96])
    fig.savefig(path, dpi=130, bbox_inches="tight")
    plt.close(fig)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--market", default="um", choices=["um", "spot"])
    ap.add_argument("--symbols", help="comma separated; default = everything stored")
    ap.add_argument("--pump", type=float, default=0.30,
                    help="gain that counts as a pump (0.30 = +30%%)")
    ap.add_argument("--horizon", type=int, default=1440,
                    help="minutes to look forward")
    ap.add_argument("--ma-window", type=int, default=20)
    ap.add_argument("--prev-ratio", type=float, default=8.0)
    ap.add_argument("--ma-ratio", type=float, default=8.0)
    ap.add_argument("--cooldown", type=int, default=60)
    ap.add_argument("--min-vol", type=float, default=20_000.0)
    ap.add_argument("--quintiles", type=int, default=5)
    ap.add_argument("--min-symbols", type=int, default=6,
                    help="buckets with fewer distinct symbols are flagged thin")
    ap.add_argument("--exclude", help="comma separated symbols to drop")
    ap.add_argument("--max-per-symbol", type=int, default=0,
                    help="cap events per symbol (0 = no cap) so one long-history "
                         "pair cannot dominate the sample")
    args = ap.parse_args()

    syms = ([s.strip().upper() for s in args.symbols.split(",")]
            if args.symbols else klines.stored_symbols(args.market))
    if args.exclude:
        drop = {s.strip().upper() for s in args.exclude.split(",")}
        syms = [s for s in syms if s not in drop]
    if not syms:
        sys.exit(f"no stored {args.market} data. run: python vss.py download")

    print(f"scanning {len(syms)} symbols on {args.market} …")
    parts = []
    for s in syms:
        e = build_events(s, args.market, args.ma_window, args.prev_ratio,
                         args.ma_ratio, args.cooldown, args.min_vol,
                         args.horizon, args.pump)
        if not e.empty:
            parts.append(e)
    if not parts:
        sys.exit("no spike events — loosen the thresholds")

    ev = pd.concat(parts, ignore_index=True).sort_values("ts")
    if args.max_per_symbol > 0:
        ev = (ev.groupby("symbol", group_keys=False)
                .apply(lambda g: g.sample(min(len(g), args.max_per_symbol),
                                          random_state=7))
                .sort_values("ts").reset_index(drop=True))
    CHART_DIR.mkdir(parents=True, exist_ok=True)
    ev.to_csv(OUT_DIR / "pump_events.csv", index=False)

    # Symbols with longer history contribute more events. If one pair dominates,
    # every table below is really describing that pair.
    share = ev["symbol"].value_counts(normalize=True)
    if share.iloc[0] > 0.15:
        top = share.index[0]
        alt = ev[ev["symbol"] != top]
        print(f"\n⚠️  {top} is {share.iloc[0] * 100:.0f}% of all events "
              f"({int(share.iloc[0] * len(ev)):,} of {len(ev):,}) — it simply has "
              f"more history than the rest.\n"
              f"    base rate with it: {ev['pumped'].mean() * 100:.2f}%   "
              f"without it: {alt['pumped'].mean() * 100:.2f}%\n"
              f"    re-run with --exclude {top} (or --max-per-symbol 200) to check "
              f"any finding below survives.")

    base_rate = ev["pumped"].mean()
    hrs = args.horizon / 60
    print(f"\n{'=' * 78}")
    print(f"{len(ev):,} spikes across {ev['symbol'].nunique()} symbols  "
          f"({ev['dt'].min():%Y-%m-%d} .. {ev['dt'].max():%Y-%m-%d})")
    print(f"pump = +{args.pump * 100:.0f}% within {hrs:.0f}h of the next bar's open")
    print(f"BASE RATE = {base_rate * 100:.1f}%   "
          f"median best-case move = {ev['fwd_max'].median() * 100:+.1f}%")
    print(f"{'=' * 78}")
    print("  a condition only matters if its pump rate beats the base rate by")
    print("  more than noise (|z| >= 2) AND spans enough distinct symbols.\n")

    tables = {}
    for col, desc in FEATURES.items():
        if col not in ev.columns:
            continue
        g = bucket_table(ev, col, args.quintiles, base_rate, args.min_symbols)
        if g.empty:
            continue
        tables[col] = g
        print(f"  {col}  —  {desc}")
        print(fmt(g))
        print()

    # ranked summary: strongest usable spread per feature
    rank = []
    for col, g in tables.items():
        ok = g[~g["thin"]]
        if len(ok) < 2:
            continue
        best, worst = ok.loc[ok["lift"].idxmax()], ok.loc[ok["lift"].idxmin()]
        rank.append({
            "feature": col,
            "spread_pp": (best["pump_rate"] - worst["pump_rate"]) * 100,
            "best_bucket": str(best["bucket"]),
            "best_rate": best["pump_rate"] * 100,
            "best_z": best["z"],
            "worst_rate": worst["pump_rate"] * 100,
        })
    if rank:
        r = pd.DataFrame(rank).sort_values("spread_pp", ascending=False)
        print(f"{'=' * 78}\nRANKED BY USABLE SPREAD (thin buckets excluded)\n{'=' * 78}")
        print(r.to_string(index=False, float_format=lambda v: f"{v:.1f}"))

    chart(tables, base_rate, args.pump, args.horizon,
          CHART_DIR / "pump_conditions.png")
    print(f"\nevents -> {OUT_DIR / 'pump_events.csv'}")
    print(f"chart  -> {CHART_DIR / 'pump_conditions.png'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
