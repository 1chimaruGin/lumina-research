#!/usr/bin/env python3
"""
Find the best 1m x 5m spike-threshold combination — per symbol or across all.

    python optimize_thresholds.py --symbol SKYAIUSDT --pump 0.30
    python optimize_thresholds.py --symbol BLESSUSDT --pump 0.20 --horizon 720
    python optimize_thresholds.py --all --min-events 30

This is the "5m x150 AND 1m x50" idea made testable. A spike fires only when
BOTH timeframes are stretched at once, and the script sweeps the whole grid of
(1m threshold, 5m threshold) pairs to find which corner of it actually precedes
a pump for that particular symbol.

No look-ahead in the 5m leg
--------------------------
The obvious way to build a 5m ratio on a 1m chart is to take the completed 5m
candle's volume — but at minute 1 of that candle you would be using volume from
minutes 2-5 that has not happened yet. TradingView's `request.security` does
exactly this and repaints.

Here the 5m leg is instead the RUNNING sum of 1m volume so far inside the
current 5m bucket, measured against the mean of previous COMPLETED 5m buckets.
That is what a live scanner can actually see at that instant, so a result here
is reproducible in production rather than an artefact of hindsight.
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


def build_ratios(df: pd.DataFrame, ma_1m: int, ma_5m: int,
                 ratio_type: str = "ma", mode: str = "pine",
                 vol_basis: str = "base") -> pd.DataFrame:
    """
    1m and repaint-free running-5m ratios, aligned on 1m bars.

    Two definitions, because they are not interchangeable and people quote both
    as "x150":
      ma   — volume / mean(previous N bars)      (this project's default)
      prev — volume / previous bar's volume      (TradingView's volume/volume[1])
    `prev` reaches far higher numbers than `ma`, since one quiet bar in the
    denominator is enough. A "150x" quoted from a TradingView script is almost
    always this one.
    """
    d = df.copy().reset_index(drop=True)
    # TradingView plots BASE volume (contracts), not USD. Ratios computed on the
    # two bases are close but not equal, so a threshold copied off a TV chart
    # only reproduces here on the same basis.
    v = d["volume" if vol_basis == "base" else "quote_volume"].astype(float)

    base1_ma = v.shift(1).rolling(ma_1m, min_periods=ma_1m).mean()
    base1_prev = v.shift(1)
    d["r1_ma"] = v / base1_ma.where(base1_ma > 0)
    d["r1_prev"] = v / base1_prev.where(base1_prev > 0)

    # running position inside the current 5m bucket (what a live scanner sees)
    bucket = (d["ts"] // 300_000).astype("int64")
    run5 = v.groupby(bucket).cumsum()

    # completed 5m bucket volumes; shifted so the current incomplete bucket
    # never contributes to its own baseline
    per5 = v.groupby(bucket).sum()
    base5_ma = bucket.map(per5.shift(1).rolling(ma_5m, min_periods=ma_5m).mean())
    base5_prev = bucket.map(per5.shift(1))

    d["r5_ma"] = run5 / base5_ma.where(base5_ma > 0)
    d["r5_prev"] = run5 / base5_prev.where(base5_prev > 0)

    if mode == "pine":
        # "God of Scalper" on a 1m chart: BOTH legs are 1m. Its "5m" readout is
        # volume/volume[1] on the CHART timeframe, and its "1m" readout is
        # volume/sma(volume[1],N) fetched via request.security("1"). So a chart
        # showing "5m:181.6x / 1m:79.9x" is one 1m bar measured two ways, not
        # two timeframes. t5 -> prev ratio, t1 -> ma ratio.
        d["r5"] = d["r1_prev"]
        d["r1"] = d["r1_ma"]
    else:
        d["r1"] = d[f"r1_{ratio_type}"]
        d["r5"] = d[f"r5_{ratio_type}"]
    d["base_qv"] = base1_ma
    return d


def forward_max(d: pd.DataFrame, horizon: int) -> np.ndarray:
    """
    Best gain reachable from the NEXT bar's open, over the next `horizon` bars.

    Done as a reversed rolling max so it is O(n) rather than a Python loop of
    slice-maxima — at 260k bars x 300 symbols the naive version is the whole
    runtime.
    """
    high = d["high"].to_numpy(float)
    op = d["open"].to_numpy(float)
    n = len(d)
    fwd_hi = (pd.Series(high[::-1]).rolling(horizon, min_periods=horizon)
              .max().to_numpy()[::-1])          # fwd_hi[j] = max(high[j : j+horizon])
    out = np.full(n, np.nan)
    entry = op[1:]
    ok = entry > 0
    out[:-1] = np.where(ok, fwd_hi[1:] / np.where(ok, entry, 1.0) - 1.0, np.nan)
    return out


def sweep(d: pd.DataFrame, t1_grid, t5_grid, pump: float, horizon: int,
          cooldown: int, min_qv: float, fwd: np.ndarray) -> pd.DataFrame:
    qv = d["quote_volume"].to_numpy(float)
    r1 = d["r1"].to_numpy(float)
    r5 = d["r5"].to_numpy(float)
    valid = np.isfinite(fwd)

    rows = []
    for t1 in t1_grid:
        for t5 in t5_grid:
            m = (r1 >= t1) & (r5 >= t5) & (qv >= min_qv) & valid
            idx = np.flatnonzero(m)
            if idx.size == 0:
                continue
            kept, last = [], -(10 ** 9)
            for i in idx:
                if i - last >= cooldown:
                    kept.append(i)
                    last = i
            if not kept:
                continue
            f = fwd[kept]
            rows.append({
                "t1": t1, "t5": t5, "n": len(kept),
                "pump_rate": float((f >= pump).mean()),
                "med_max": float(np.median(f)),
                "mean_max": float(f.mean()),
            })
    return pd.DataFrame(rows)


def heatmap(res: pd.DataFrame, base_rate: float, title: str, path: Path,
            min_events: int) -> None:
    if res.empty:
        return
    ok = res[res["n"] >= min_events]
    if ok.empty:
        ok = res
    piv = ok.pivot(index="t5", columns="t1", values="pump_rate") * 100
    cnt = ok.pivot(index="t5", columns="t1", values="n")

    fig, ax = plt.subplots(figsize=(1.1 * len(piv.columns) + 4,
                                    0.7 * len(piv.index) + 3))
    im = ax.imshow(piv.to_numpy(dtype=float), cmap="RdYlGn", aspect="auto",
                   origin="lower", vmin=0)
    ax.set_xticks(range(len(piv.columns)))
    ax.set_xticklabels([f"{c:g}" for c in piv.columns])
    ax.set_yticks(range(len(piv.index)))
    ax.set_yticklabels([f"{i:g}" for i in piv.index])
    ax.set_xlabel("1m-label threshold  (volume / SMA)")
    ax.set_ylabel("5m-label threshold  (volume / previous bar)")
    ax.set_title(f"{title}\npump rate %  (base {base_rate * 100:.1f}%)  "
                 f"— cell label = n events", fontsize=10)

    for yi in range(len(piv.index)):
        for xi in range(len(piv.columns)):
            val = piv.to_numpy(dtype=float)[yi, xi]
            c = cnt.to_numpy(dtype=float)[yi, xi]
            if np.isfinite(val):
                ax.text(xi, yi, f"{val:.0f}%\n{int(c)}", ha="center", va="center",
                        fontsize=7,
                        color="black" if val < np.nanmax(piv.to_numpy(dtype=float)) * 0.7
                        else "white")
    fig.colorbar(im, ax=ax, label="pump rate %")
    fig.tight_layout()
    fig.savefig(path, dpi=130, bbox_inches="tight")
    plt.close(fig)


def analyse(symbol: str, market: str, args) -> dict | None:
    df = klines.load(market, symbol)
    if len(df) < args.ma_5m * 5 + args.horizon + 500:
        return {"error": f"only {len(df):,} bars, need "
                         f"{args.ma_5m * 5 + args.horizon + 500:,}"}
    d = build_ratios(df, args.ma_1m, args.ma_5m, args.ratio_type,
                     args.mode, args.vol_basis)
    n = len(d)
    fwd = forward_max(d, args.horizon)
    base_rate = float(np.nanmean(fwd[np.isfinite(fwd)] >= args.pump))

    t1_grid = [float(x) for x in args.t1_grid.split(",")]
    t5_grid = [float(x) for x in args.t5_grid.split(",")]
    res = sweep(d, t1_grid, t5_grid, args.pump, args.horizon,
                args.cooldown, args.min_vol, fwd)
    if res.empty:
        return {"error": "no bar in the whole history satisfies both thresholds "
                         "at once (try --ratio-type prev, or lower the grid)",
                "base_rate": base_rate}
    res["symbol"] = symbol
    res["base_rate"] = base_rate
    res["lift"] = np.where(base_rate > 0, res["pump_rate"] / base_rate, np.nan)
    return {"symbol": symbol, "res": res, "base_rate": base_rate,
            "bars": n, "d": d}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbol")
    ap.add_argument("--all", action="store_true", help="every stored symbol")
    ap.add_argument("--market", default="um", choices=["um", "spot"])
    ap.add_argument("--pump", type=float, default=0.30)
    ap.add_argument("--horizon", type=int, default=2880,
                    help="minutes forward (default 48h — these moves often need "
                         "more than a day to build)")
    ap.add_argument("--ma-1m", type=int, default=20)
    ap.add_argument("--ma-5m", type=int, default=20)
    ap.add_argument("--cooldown", type=int, default=60)
    ap.add_argument("--min-vol", type=float, default=5_000.0)
    ap.add_argument("--min-events", type=int, default=15)
    ap.add_argument("--mode", default="pine", choices=["pine", "tf"],
                    help="pine = both legs on 1m as the Scalper indicator plots "
                         "them (t5=volume/volume[1], t1=volume/SMA); "
                         "tf = true 1m vs running-5m")
    ap.add_argument("--vol-basis", default="base", choices=["base", "quote"],
                    help="base = contracts, as TradingView plots; quote = USD")
    ap.add_argument("--ratio-type", default="ma", choices=["ma", "prev"],
                    help="ma = vs mean of N prior bars; prev = vs previous bar "
                         "(TradingView's volume/volume[1]) — 'prev' is what a "
                         "quoted x150 usually means")
    ap.add_argument("--t1-grid", default="5,10,20,50,100,200")
    ap.add_argument("--t5-grid", default="5,10,20,50,100,150,300")
    args = ap.parse_args()

    if not args.symbol and not args.all:
        sys.exit("pass --symbol SYMBOL or --all")
    CHART_DIR.mkdir(parents=True, exist_ok=True)

    syms = ([args.symbol.upper()] if args.symbol
            else klines.stored_symbols(args.market))

    all_res = []
    for sym in syms:
        out = analyse(sym, args.market, args)
        if out is None or "error" in out:
            if args.symbol:
                msg = out["error"] if out else "unavailable"
                if "base_rate" in (out or {}):
                    msg += f"\n  (base rate for this symbol is {out['base_rate']*100:.2f}%)"
                sys.exit(f"{sym}: {msg}")
            continue
        all_res.append(out["res"])

        if args.symbol:
            res, base = out["res"], out["base_rate"]
            print(f"\n{'=' * 78}")
            print(f"{sym}   {out['bars']:,} 1m bars   "
                  f"pump = +{args.pump * 100:.0f}% within {args.horizon / 60:.0f}h")
            print(f"BASE RATE (any random bar) = {base * 100:.2f}%")
            print(f"{'=' * 78}")
            ok = res[res["n"] >= args.min_events].sort_values(
                ["pump_rate", "n"], ascending=[False, False])
            if ok.empty:
                print(f"  no combination reached {args.min_events} events — "
                      f"lower --min-events or widen the grid")
            else:
                print(f"  top combinations (>= {args.min_events} events)\n")
                print(f"    {'1m':>7}{'5m':>7}{'n':>7}{'pump':>9}{'lift':>8}"
                      f"{'med best':>11}")
                for _, r in ok.head(12).iterrows():
                    print(f"    {r['t1']:>7g}{r['t5']:>7g}{int(r['n']):>7}"
                          f"{r['pump_rate'] * 100:>8.1f}%{r['lift']:>7.1f}x"
                          f"{r['med_max'] * 100:>10.1f}%")
                b = ok.iloc[0]
                print(f"\n  best: 1m>={b['t1']:g}x AND 5m>={b['t5']:g}x  ->  "
                      f"{int(b['n'])} events, {b['pump_rate'] * 100:.1f}% pumped "
                      f"({b['lift']:.1f}x base)")
                if b["n"] < 30:
                    print(f"  ⚠ only {int(b['n'])} events — with this few, the best "
                          f"cell of a {len(res)}-cell grid is mostly luck. "
                          f"Treat it as a hypothesis, not a setting.")
            heatmap(res, base, f"{sym} — 1m x 5m spike thresholds",
                    CHART_DIR / f"{sym}_threshold_grid.png", args.min_events)
            print(f"\n  heatmap -> {CHART_DIR / f'{sym}_threshold_grid.png'}")

    if args.all and all_res:
        res = pd.concat(all_res, ignore_index=True)
        res.to_csv(OUT_DIR / "threshold_grid_all.csv", index=False)
        g = (res[res["n"] >= args.min_events]
             .groupby(["t1", "t5"])
             .agg(symbols=("symbol", "nunique"), events=("n", "sum"),
                  pump_rate=("pump_rate", "mean"), lift=("lift", "mean"))
             .reset_index())
        # A cell only a handful of symbols can even reach tells you about those
        # symbols, not about the threshold. Require broad support.
        need = max(int(res["symbol"].nunique() * 0.5), 10)
        thin = g[g["symbols"] < need]
        g = g[g["symbols"] >= need].sort_values("lift", ascending=False)
        print(f"\n{'=' * 78}\nACROSS {res['symbol'].nunique()} SYMBOLS "
              f"— averaged, so one lucky coin cannot own the top row\n{'=' * 78}")
        print(f"(only cells reachable by >= {need} of "
              f"{res['symbol'].nunique()} symbols; {len(thin)} narrow cells hidden)\n")
        print(g.head(20).to_string(index=False, float_format=lambda v: f"{v:.3f}"))
        print(f"\nfull grid -> {OUT_DIR / 'threshold_grid_all.csv'}")

        # per-symbol winners: does the best combo differ by symbol?
        best = (res[res["n"] >= args.min_events]
                .sort_values("pump_rate", ascending=False)
                .groupby("symbol").head(1)
                .sort_values("pump_rate", ascending=False))
        best.to_csv(OUT_DIR / "threshold_best_per_symbol.csv", index=False)
        print(f"\ntop 15 symbols by their own best combination:")
        print(best.head(15)[["symbol", "t1", "t5", "n", "pump_rate", "lift"]]
              .to_string(index=False, float_format=lambda v: f"{v:.3f}"))
        print(f"\n⚠ these are each symbol's BEST cell out of "
              f"{res.groupby('symbol').size().median():.0f} tried — the winning "
              f"number is biased high by the search itself. Confirm any pick on a "
              f"later period before trading it.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
