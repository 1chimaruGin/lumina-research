#!/usr/bin/env python3
"""
Full-universe backtest of the spike rule, searching for a >=90% accuracy config.

    python backtest_all.py --sweep
    python backtest_all.py --tp 0.05 --sl 0.30 --hold 2880

Two different things get called "accuracy", and they have opposite properties:

  PUMP PRECISION — of the spikes that fired, what share went up >= X%?
      Bounded by how often the move happens at all. Cannot be tuned upward.

  TRADE WIN RATE — of the trades taken, what share closed green?
      Trivially tunable: a tight target with a wide stop wins almost always.
      90% is easy here. Whether it *earns* anything is a separate question, so
      this script always prints win rate next to net expectancy after costs.

The point of running both is that the second one reaches 90% and the first one
does not, and the difference is where the money actually is.

Rule matches the Scalper indicator on a 1m chart: both legs on 1m, base
(contract) volume, `t5` = volume/volume[1] and `t1` = volume/SMA(volume[1],N).
Entry is the next bar's open. Intrabar ties resolve to the stop.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from vss import klines                                    # noqa: E402
from vss.config import OUT_DIR                            # noqa: E402

BPS = 1e-4


def spike_index(df: pd.DataFrame, t1: float, t5: float, ma_n: int,
                cooldown: int, min_qv: float) -> np.ndarray:
    v = df["volume"].astype(float)                 # base volume, as TradingView
    prev = v.shift(1)
    ma = v.shift(1).rolling(ma_n, min_periods=ma_n).mean()
    r5 = v / prev.where(prev > 0)
    r1 = v / ma.where(ma > 0)
    hit = ((r5 >= t5) & (r1 >= t1)
           & (df["quote_volume"].astype(float) >= min_qv)).fillna(False)
    idx = np.flatnonzero(hit.to_numpy())
    kept, last = [], -(10 ** 9)
    for i in idx:
        if i - last >= cooldown:
            kept.append(i)
            last = i
    return np.asarray(kept, dtype=np.int64)


def simulate(df: pd.DataFrame, idx: np.ndarray, tp: float, sl: float,
             hold: int, fee_bps: float, slip_k: float,
             notional: float) -> pd.DataFrame:
    """First-touch TP/SL simulation. Stop wins any same-bar tie."""
    o = df["open"].to_numpy(float)
    h = df["high"].to_numpy(float)
    l = df["low"].to_numpy(float)
    c = df["close"].to_numpy(float)
    qv = df["quote_volume"].to_numpy(float)
    n = len(df)

    rows = []
    for i in idx:
        e = i + 1
        if e + hold >= n:
            continue
        entry = o[e]
        if not np.isfinite(entry) or entry <= 0:
            continue
        hi = h[e:e + hold]
        lo = l[e:e + hold]
        tp_px = entry * (1 + tp)
        sl_px = entry * (1 - sl)

        t_hit = np.argmax(hi >= tp_px) if (hi >= tp_px).any() else 10 ** 9
        s_hit = np.argmax(lo <= sl_px) if (lo <= sl_px).any() else 10 ** 9

        if s_hit <= t_hit and s_hit < 10 ** 9:         # tie -> stop
            gross, bars, why = -sl, s_hit, "sl"
        elif t_hit < 10 ** 9:
            gross, bars, why = tp, t_hit, "tp"
        else:
            gross, bars, why = c[e + hold - 1] / entry - 1.0, hold - 1, "timeout"

        part_in = notional / max(qv[i], 1.0)
        part_out = notional / max(qv[min(e + bars, n - 1)], 1.0)
        slip = slip_k * (np.sqrt(part_in) + np.sqrt(part_out))
        net = gross - 2 * fee_bps * BPS - slip

        rows.append({"bar": i, "gross": gross, "net": net, "bars": bars,
                     "reason": why, "slip": slip})
    return pd.DataFrame(rows)


def run(symbols, market, t1, t5, ma_n, cooldown, min_qv, tp, sl, hold,
        fee_bps, slip_k, notional) -> pd.DataFrame:
    parts = []
    for s in symbols:
        df = klines.load(market, s)
        if len(df) < ma_n + hold + 100:
            continue
        idx = spike_index(df, t1, t5, ma_n, cooldown, min_qv)
        if idx.size == 0:
            continue
        t = simulate(df, idx, tp, sl, hold, fee_bps, slip_k, notional)
        if not t.empty:
            t["symbol"] = s
            parts.append(t)
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()


def summarise(t: pd.DataFrame, **cfg) -> dict:
    if t.empty:
        return {**cfg, "n": 0}
    g, nt = t["gross"].to_numpy(), t["net"].to_numpy()
    wins_g, wins_n = g > 0, nt > 0
    return {
        **cfg,
        "n": len(t),
        "symbols": t["symbol"].nunique(),
        "win_gross": float(wins_g.mean()),
        "win_net": float(wins_n.mean()),
        "avg_win": float(nt[wins_n].mean()) if wins_n.any() else 0.0,
        "avg_loss": float(nt[~wins_n].mean()) if (~wins_n).any() else 0.0,
        "exp_net": float(nt.mean()),
        "total_usd": float(nt.sum() * cfg.get("notional", 200)),
        "med_bars": float(t["bars"].median()),
        "avg_slip_bps": float(t["slip"].mean() / BPS),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--market", default="um")
    ap.add_argument("--symbols")
    ap.add_argument("--t1", type=float, default=50.0, help="volume/SMA leg")
    ap.add_argument("--t5", type=float, default=150.0, help="volume/prev-bar leg")
    ap.add_argument("--ma-n", type=int, default=10)
    ap.add_argument("--cooldown", type=int, default=60)
    ap.add_argument("--min-qv", type=float, default=5_000.0)
    ap.add_argument("--tp", type=float, default=0.05)
    ap.add_argument("--sl", type=float, default=0.30)
    ap.add_argument("--hold", type=int, default=2880)
    ap.add_argument("--fee-bps", type=float, default=5.0)
    ap.add_argument("--slip-k", type=float, default=0.02)
    ap.add_argument("--notional", type=float, default=200.0)
    ap.add_argument("--sweep", action="store_true",
                    help="search TP/SL space for a >=90%% win rate")
    args = ap.parse_args()

    syms = ([s.strip().upper() for s in args.symbols.split(",")]
            if args.symbols else klines.stored_symbols(args.market))
    if not syms:
        sys.exit("no stored data — run: python vss.py download")
    print(f"{len(syms)} symbols | rule: 1m(vol/SMA{args.ma_n}) >= {args.t1:g}x "
          f"AND 5m(vol/prev) >= {args.t5:g}x, base volume\n")

    if not args.sweep:
        t = run(syms, args.market, args.t1, args.t5, args.ma_n, args.cooldown,
                args.min_qv, args.tp, args.sl, args.hold, args.fee_bps,
                args.slip_k, args.notional)
        s = summarise(t, tp=args.tp, sl=args.sl, hold=args.hold,
                      notional=args.notional)
        for k, v in s.items():
            print(f"  {k:>14}: {v}")
        if not t.empty:
            t.to_csv(OUT_DIR / "backtest_all_trades.csv", index=False)
        return 0

    grid = []
    for tp in (0.01, 0.02, 0.03, 0.05, 0.10, 0.20, 0.30):
        for sl in (0.03, 0.05, 0.10, 0.20, 0.30, 0.50, 0.90):
            grid.append((tp, sl))

    rows = []
    for k, (tp, sl) in enumerate(grid, 1):
        t = run(syms, args.market, args.t1, args.t5, args.ma_n, args.cooldown,
                args.min_qv, tp, sl, args.hold, args.fee_bps, args.slip_k,
                args.notional)
        rows.append(summarise(t, tp=tp, sl=sl, notional=args.notional))
        print(f"  [{k}/{len(grid)}] tp={tp:<5g} sl={sl:<5g} "
              f"win={rows[-1].get('win_net', 0) * 100:5.1f}%  "
              f"exp={rows[-1].get('exp_net', 0) * 100:+6.3f}%", flush=True)

    res = pd.DataFrame(rows)
    res = res[res["n"] > 0].sort_values("win_net", ascending=False)
    res.to_csv(OUT_DIR / "backtest_all_sweep.csv", index=False)

    show = ["tp", "sl", "n", "symbols", "win_net", "exp_net", "total_usd",
            "avg_win", "avg_loss", "avg_slip_bps"]
    print(f"\n{'=' * 84}\nRANKED BY WIN RATE (net of fees + slippage)\n{'=' * 84}")
    print(res[show].head(18).to_string(index=False,
                                       float_format=lambda v: f"{v:.4f}"))

    hit90 = res[res["win_net"] >= 0.90]
    print(f"\n{'=' * 84}")
    if hit90.empty:
        best = res.iloc[0]
        print(f"NOTHING reached 90%. Best win rate = {best['win_net'] * 100:.1f}% "
              f"at tp={best['tp']:g}/sl={best['sl']:g}, "
              f"expectancy {best['exp_net'] * 100:+.3f}%/trade")
    else:
        print(f"{len(hit90)} config(s) reached >= 90% win rate:")
        print(hit90[show].to_string(index=False,
                                    float_format=lambda v: f"{v:.4f}"))
        prof = hit90[hit90["exp_net"] > 0]
        print(f"\n  of those, {len(prof)} have POSITIVE expectancy after costs.")
        if prof.empty:
            print("  every 90% config loses money: the wide stop gives back more\n"
                  "  on its rare losses than the tight target collects on its\n"
                  "  many wins. High accuracy, negative edge.")

    prof = res[res["exp_net"] > 0].sort_values("exp_net", ascending=False)
    print(f"\n{'=' * 84}\nRANKED BY EXPECTANCY (what actually makes money)\n{'=' * 84}")
    if prof.empty:
        print("  no configuration has positive expectancy after costs.")
    else:
        print(prof[show].head(10).to_string(index=False,
                                            float_format=lambda v: f"{v:.4f}"))
    print(f"\nsweep -> {OUT_DIR / 'backtest_all_sweep.csv'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
