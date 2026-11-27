"""
Command line entry point.

    python -m vss universe        # pick the low-liquidity hunting ground
    python -m vss download        # bulk 1m history from data.binance.vision
    python -m vss coverage        # what data do we actually have?
    python -m vss detect          # spike events + forward-return labels
    python -m vss research        # is the spike tradeable at all?
    python -m vss backtest        # honest P&L with fees + impact
    python -m vss sweep           # walk-forward parameter selection
    python -m vss live            # binance websocket scanner
    python -m vss live-ccxt       # multi-exchange delta scanner
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from . import klines, research, universe
from .backtest import equity_curve, summarise
from .backtest import run as bt_run
from .config import (OUT_DIR, Config, CostConfig, DetectConfig, ExitConfig,
                     UniverseConfig, endpoints, override)
from .label import DEFAULT_HORIZONS, baseline_returns
from .pipeline import FrameStore, build_events, coverage

CFG_PATH = OUT_DIR / "config.json"


def _log(verbose: bool = False):
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)-14s %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stdout,
    )


def _load_cfg(args) -> Config:
    cfg = Config.load(args.config) if getattr(args, "config", None) else (
        Config.load(CFG_PATH) if CFG_PATH.exists() else Config()
    )
    cfg.universe = override(
        cfg.universe, market=getattr(args, "market", None),
        vol24h_min=getattr(args, "vol_min", None),
        vol24h_max=getattr(args, "vol_max", None),
        max_symbols=getattr(args, "max_symbols", None),
    )
    cfg.detect = override(
        cfg.detect,
        ma_window=getattr(args, "ma_window", None),
        ma_ratio_min=getattr(args, "ma_ratio", None),
        prev_ratio_min=getattr(args, "prev_ratio", None),
        z_min=getattr(args, "z_min", None),
        min_spike_quote_vol=getattr(args, "min_vol", None),
        cooldown_bars=getattr(args, "cooldown", None),
    )
    cfg.cost = override(
        cfg.cost,
        notional_usd=getattr(args, "notional", None),
        taker_fee_bps=getattr(args, "fee_bps", None),
        slip_k=getattr(args, "slip_k", None),
    )
    cfg.exit = override(
        cfg.exit,
        side=getattr(args, "side", None),
        entry=getattr(args, "entry", None),
        tp_pct=getattr(args, "tp", None),
        sl_pct=getattr(args, "sl", None),
        trail_pct=getattr(args, "trail", None),
        max_hold_bars=getattr(args, "hold", None),
    )
    # futures and spot have different taker fees; follow the market unless told
    if getattr(args, "fee_bps", None) is None:
        cfg.cost = replace(cfg.cost,
                           taker_fee_bps=endpoints(cfg.universe.market)["taker_fee_bps"])
    return cfg


def _store(cfg: Config, args) -> FrameStore:
    market = cfg.universe.market

    # An explicit --symbols is authoritative: testing one pair must not require
    # it to be in the saved universe.
    if getattr(args, "symbols", None):
        syms = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    else:
        syms = universe.load(market) or klines.stored_symbols(market)

    missing = [s for s in syms if not klines.store_path(market, s).exists()]
    syms = [s for s in syms if s not in missing]
    if missing:
        print(f"⚠️  no {market} data on disk for {len(missing)} symbol(s): "
              f"{', '.join(missing[:8])}{' …' if len(missing) > 8 else ''}\n"
              f"    fix: python -m vss download --market {market} "
              f"--symbols {','.join(missing[:3])} --days 60")
    if not syms:
        stored = klines.stored_symbols(market)
        print(f"❌ nothing to work with on market '{market}' "
              f"({len(stored)} symbols stored).")
        if not stored:
            other = "spot" if market == "um" else "um"
            if klines.stored_symbols(other):
                print(f"    note: you do have data for '{other}'. "
                      f"The market is remembered in out/config.json — "
                      f"pass --market {other} to switch back.")
    if getattr(args, "limit_symbols", None):
        syms = syms[: args.limit_symbols]

    start = end = None
    if getattr(args, "days", None):
        end = datetime.now(timezone.utc)
        start = end - timedelta(days=args.days)
    return FrameStore(cfg.universe.market, syms, start=start, end=end)


def _out(name: str) -> Path:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    return OUT_DIR / name


# ── commands ────────────────────────────────────────────────────────────────

def cmd_universe(args):
    cfg = _load_cfg(args)
    rows = universe.run_build(cfg.universe)
    path = universe.save(cfg.universe.market, rows)
    df = pd.DataFrame(rows)
    print(f"\n{len(rows)} symbols -> {path}\n")
    if not df.empty:
        show = df.head(30)[["symbol", "price", "quote_volume_24h", "vol_1h_est", "change_24h"]]
        print(research.format_table(show, "{:,.4f}"))
    cfg.save(CFG_PATH)


def cmd_download(args):
    cfg = _load_cfg(args)
    syms = universe.load(cfg.universe.market)
    if args.symbols:
        syms = [s.upper() for s in args.symbols.split(",")]
    if not syms:
        print("no universe — run `python -m vss universe` first")
        return
    if args.limit_symbols:
        syms = syms[: args.limit_symbols]

    end = date.today() - timedelta(days=1)      # archives lag ~1 day
    start = end - timedelta(days=args.days)
    print(f"downloading {len(syms)} symbols, {start} .. {end} ({cfg.universe.market})")
    res = asyncio.run(klines.download_many(cfg.universe.market, syms, start, end,
                                           concurrency=args.concurrency))
    total = sum(res.values())
    empty = [s for s, n in res.items() if n == 0]
    print(f"\n{total:,} bars across {len(res) - len(empty)} symbols")
    if empty:
        print(f"no data for {len(empty)}: {', '.join(empty[:12])}"
              f"{' …' if len(empty) > 12 else ''}")
    if args.tail:
        print("topping up the last 25h over REST …")
        asyncio.run(klines.update_tail(cfg.universe.market, syms))


def cmd_coverage(args):
    cfg = _load_cfg(args)
    cov = coverage(_store(cfg, args))
    if cov.empty:
        print("no stored data — run `python -m vss download`")
        return
    cov = cov.sort_values("bars", ascending=False)
    cov.to_csv(_out("coverage.csv"), index=False)
    print(research.format_table(cov.head(40), "{:,.4f}"))
    print(f"\n{len(cov)} symbols, {cov['bars'].sum():,} bars, "
          f"median completeness {cov['completeness'].median():.3f}")
    thin = cov[cov["completeness"] < 0.9]
    if not thin.empty:
        print(f"⚠️  {len(thin)} symbols below 90% bar completeness — "
              f"gaps inflate volume ratios, consider excluding them")


def cmd_detect(args):
    cfg = _load_cfg(args)
    store = _store(cfg, args)
    print(f"detecting over {len(store)} {cfg.universe.market} symbols "
          f"(ma_ratio>={cfg.detect.ma_ratio_min}, prev_ratio>={cfg.detect.prev_ratio_min}, "
          f"min ${cfg.detect.min_spike_quote_vol:,.0f}/candle) …")
    ev = build_events(store, cfg, label=not args.no_label)
    if ev.empty:
        print("no events — loosen the thresholds or download more history")
        return
    path = _out("events.parquet")
    ev.to_parquet(path, index=False)
    ev.to_csv(_out("events.csv"), index=False)
    print(f"{len(ev):,} events -> {path}")
    print(f"  symbols hit : {ev['symbol'].nunique()}")
    print(f"  period      : {ev['dt'].min()} .. {ev['dt'].max()}")
    print(f"  per day     : {len(ev) / max((ev['dt'].max() - ev['dt'].min()).days, 1):.1f}")
    cfg.save(CFG_PATH)


def _load_events() -> pd.DataFrame:
    path = _out("events.parquet")
    if not path.exists():
        print("no events.parquet — run `python -m vss detect` first")
        sys.exit(1)
    return pd.read_parquet(path)


def cmd_research(args):
    cfg = _load_cfg(args)
    ev = _load_events()
    store = _store(cfg, args)

    print(f"\n=== SPIKE EDGE — {len(ev):,} events, {ev['symbol'].nunique()} symbols ===")
    base = None
    if not args.no_baseline:
        print("sampling unconditional baseline …")
        base = baseline_returns(store, n_samples=args.baseline_samples)

    tbl = research.edge_table(ev, base, DEFAULT_HORIZONS)
    tbl.to_csv(_out("edge_table.csv"), index=False)
    print("\n-- forward returns from the next bar's open (no costs) --")
    print(research.format_table(tbl))
    print("\n  lift = spike mean − baseline mean.  |t| < 2 ⇒ indistinguishable from noise.")
    print("  mfe/mae are the best/worst price the trade ever saw — NOT achievable P&L.")

    d = research.directional_split(ev, args.horizon)
    if not d.empty:
        print(f"\n-- direction vs taker aggressor (fwd {args.horizon}m) --")
        print(research.format_table(d))

    for col in ("ma_ratio", "quote_volume", "base_ma", "taker_buy_share",
                "ret_spike", "range_pct", "pre_move"):
        b = research.bucket_report(ev, col, args.horizon)
        if not b.empty:
            print(f"\n-- fwd {args.horizon}m by {col} quintile --")
            print(research.format_table(b))

    h = research.hour_report(ev, args.horizon)
    if not h.empty:
        print(f"\n-- fwd {args.horizon}m by UTC hour --")
        print(research.format_table(h))

    s = research.symbol_report(ev, args.horizon, top=15)
    if not s.empty:
        s.to_csv(_out("symbol_report.csv"), index=False)
        print(f"\n-- best/worst symbols (fwd {args.horizon}m) --")
        print(research.format_table(s))
        print("  if the total is carried by 2-3 tickers it is not an edge, it is a story.")


def cmd_backtest(args):
    cfg = _load_cfg(args)
    ev = _load_events()
    store = _store(cfg, args)

    print(f"\n=== BACKTEST  side={cfg.exit.side} entry={cfg.exit.entry} "
          f"tp={cfg.exit.tp_pct:.1%} sl={cfg.exit.sl_pct:.1%} "
          f"trail={cfg.exit.trail_pct:.1%} hold={cfg.exit.max_hold_bars}m "
          f"size=${cfg.cost.notional_usd:,.0f} ===")

    if args.slip_sweep:
        _slip_sweep(ev, store, cfg, args)
        return

    sides = ["long", "short", "rule", "contra"] if args.all_sides else [cfg.exit.side]
    rows = []
    for side in sides:
        ecfg = replace(cfg.exit, side=side)
        trades = bt_run(ev, store, ecfg, cfg.cost, max_concurrent=args.max_concurrent)
        rows.append(summarise(trades, label=side))
        if side == cfg.exit.side:
            trades.to_csv(_out("trades.csv"), index=False)
            eq = equity_curve(trades)
            eq.to_csv(_out("equity.csv"), index=False)
            if not eq.empty:
                print(f"\ndaily P&L -> {_out('equity.csv')}  "
                      f"({(eq['pnl'] > 0).mean():.0%} of days green)")

    print("\n" + research.format_table(pd.DataFrame(rows), "{:,.4f}"))
    print("\n  costs charged: 2× taker fee + sqrt-impact slippage vs that bar's dollar volume.")
    print("  intrabar ties resolve to the STOP, never the target.")
    cfg.save(CFG_PATH)


def _slip_sweep(ev, store, cfg, args):
    """
    How much slippage can the signal absorb before it dies?

    On these pairs the signal is worth tens of bps and impact is worth hundreds,
    so this single table decides whether anything downstream is worth building.
    The breakeven `slip_k` is the number to argue about — measure your real fills
    against it before trusting any P&L above.
    """
    ks = [float(x) for x in args.slip_sweep.split(",")]
    sides = ["long", "short", "rule", "contra"] if args.all_sides else [cfg.exit.side]
    rows = []
    for k in ks:
        cost = replace(cfg.cost, slip_k=k)
        for side in sides:
            ecfg = replace(cfg.exit, side=side)
            trades = bt_run(ev, store, ecfg, cost, max_concurrent=args.max_concurrent)
            s = summarise(trades, label=side)
            rows.append({
                "slip_k": k, "side": side, "n": s.get("n", 0),
                "avg_slip_bps": s.get("avg_slip_bps"),
                "win_rate": s.get("win_rate"),
                "pnl_per_day": s.get("pnl_per_day"),
                "pnl_per_trade": s.get("pnl_per_trade"),
                "profit_factor": s.get("profit_factor"),
            })
    df = pd.DataFrame(rows)
    df.to_csv(_out("slip_sweep.csv"), index=False)
    print("\n-- P&L vs slippage assumption --")
    print(research.format_table(df, "{:,.4f}"))
    alive = df[df["pnl_per_day"] > 0]
    if alive.empty:
        print("\n  nothing survives at any slippage tested, including zero. "
              "the signal does not pay for its own fees.")
    else:
        print(f"\n  positive only at slip_k <= {alive['slip_k'].max():.4f} "
              f"(~{alive.loc[alive['slip_k'].idxmax(), 'avg_slip_bps']:.0f}bps round trip). "
              f"measure your real fills against that before trusting it.")


def cmd_sweep(args):
    from .sweep import (DEFAULT_DETECT_GRID, DEFAULT_EXIT_GRID, run_sweep,
                        walk_forward)

    cfg = _load_cfg(args)
    store = _store(cfg, args)
    dgrid = json.loads(args.detect_grid) if args.detect_grid else DEFAULT_DETECT_GRID
    egrid = json.loads(args.exit_grid) if args.exit_grid else DEFAULT_EXIT_GRID
    n_combos = 1
    for g in (dgrid, egrid):
        for v in g.values():
            n_combos *= len(v)
    print(f"grid: {n_combos} combos over {len(store)} symbols")

    if args.in_sample:
        res = run_sweep(store, cfg, dgrid, egrid, max_concurrent=args.max_concurrent)
        res = res.sort_values(args.objective, ascending=False)
        res.to_csv(_out("sweep_insample.csv"), index=False)
        print("\n-- IN-SAMPLE (this is the search, not the edge) --")
        print(research.format_table(res.head(20), "{:,.4f}"))

    folds, oos = walk_forward(store, cfg, dgrid, egrid, n_folds=args.folds,
                              objective=args.objective, min_trades=args.min_trades,
                              max_concurrent=args.max_concurrent)
    if folds.empty:
        print("\nwalk-forward produced no folds — not enough events per fold")
        return
    folds.to_csv(_out("walkforward_folds.csv"), index=False)
    keep = [c for c in folds.columns
            if c in ("fold", "test_start", "is_score", "is_n")
            or c.startswith("oos_") and c.split("oos_")[1] in
            ("n", "win_rate", "pnl_per_day", "total_pnl", "profit_factor", "max_dd_usd")
            or c in dgrid or c in egrid]
    print("\n-- WALK-FORWARD (out of sample — this is the real number) --")
    print(research.format_table(folds[keep], "{:,.4f}"))
    if not oos.empty:
        oos.to_csv(_out("walkforward_trades.csv"), index=False)
        print("\n-- pooled OOS --")
        print(research.format_table(pd.DataFrame([summarise(oos, "OOS")]), "{:,.4f}"))


def cmd_live(args):
    from .alerts import ConsoleSink, Fanout, JsonlSink, TelegramSink, WebhookSink
    from .live import LiveScanner

    cfg = _load_cfg(args)
    syms = universe.load(cfg.universe.market)
    if args.symbols:
        syms = [s.upper() for s in args.symbols.split(",")]
    if not syms:
        print("no universe — run `python -m vss universe` first")
        return
    if args.limit_symbols:
        syms = syms[: args.limit_symbols]

    tg = TelegramSink()
    sink = Fanout([
        ConsoleSink(),
        JsonlSink(),
        WebhookSink(args.webhook) if args.webhook else None,
        tg if tg.enabled else None,
    ])
    scanner = LiveScanner(cfg.universe.market, syms, cfg.detect, sink,
                          min_elapsed_s=args.min_elapsed,
                          realert_bars=args.realert_bars)
    try:
        asyncio.run(scanner.run())
    except KeyboardInterrupt:
        print("\nstopped")


def cmd_live_ccxt(args):
    from .alerts import ConsoleSink, Fanout, JsonlSink, TelegramSink, WebhookSink
    from .live_ccxt import CcxtDeltaScanner

    cfg = _load_cfg(args)
    tg = TelegramSink()
    sink = Fanout([
        ConsoleSink(),
        JsonlSink(_out("live_alerts_ccxt.jsonl")),
        WebhookSink(args.webhook) if args.webhook else None,
        tg if tg.enabled else None,
    ])
    scanner = CcxtDeltaScanner(
        [e.strip() for e in args.exchanges.split(",")],
        sink,
        market_type=args.market_type,
        interval_s=args.interval,
        ma_ratio_min=cfg.detect.ma_ratio_min,
        min_spike_quote_vol=cfg.detect.min_spike_quote_vol,
        min_base_quote_vol=cfg.detect.min_base_quote_vol,
        fast_window_s=args.fast_window,
        baseline_window_s=args.baseline_window,
        min_history_s=args.min_history,
        vol24h_min=cfg.universe.vol24h_min,
        vol24h_max=cfg.universe.vol24h_max,
    )
    try:
        asyncio.run(scanner.run())
    except KeyboardInterrupt:
        print("\nstopped")


# ── arg wiring ──────────────────────────────────────────────────────────────

def _common(p):
    p.add_argument("--config", help="path to a saved config.json")
    p.add_argument("--market", choices=["um", "spot"], help="um = USDT-M perps")
    p.add_argument("-v", "--verbose", action="store_true")


def _detect_args(p):
    p.add_argument("--ma-window", type=int)
    p.add_argument("--ma-ratio", type=float, help="vol / SMA(prev N) threshold")
    p.add_argument("--prev-ratio", type=float, help="vol / prev bar vol threshold")
    p.add_argument("--z-min", type=float)
    p.add_argument("--min-vol", type=float, help="USD floor on the spike candle")
    p.add_argument("--cooldown", type=int, help="bars to suppress after a hit")


def _data_args(p):
    p.add_argument("--symbols", help="comma-separated override")
    p.add_argument("--limit-symbols", type=int)
    p.add_argument("--days", type=int, help="only use the last N days")


def _cost_args(p):
    p.add_argument("--notional", type=float, help="USD per trade")
    p.add_argument("--fee-bps", type=float)
    p.add_argument("--slip-k", type=float, help="sqrt-impact coefficient")


def _exit_args(p):
    p.add_argument("--side", choices=["long", "short", "rule", "contra"])
    p.add_argument("--entry", choices=["next_open", "spike_close"])
    p.add_argument("--tp", type=float)
    p.add_argument("--sl", type=float)
    p.add_argument("--trail", type=float)
    p.add_argument("--hold", type=int, help="max hold in bars (minutes)")
    p.add_argument("--max-concurrent", type=int, default=0)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser("vss", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("universe", help="select the low-liquidity symbol set")
    _common(p)
    p.add_argument("--vol-min", type=float, help="min 24h quote volume USD")
    p.add_argument("--vol-max", type=float, help="max 24h quote volume USD")
    p.add_argument("--max-symbols", type=int)
    p.set_defaults(func=cmd_universe)

    p = sub.add_parser("download", help="bulk 1m klines from data.binance.vision")
    _common(p)
    p.add_argument("--days", type=int, default=60)
    p.add_argument("--symbols")
    p.add_argument("--limit-symbols", type=int)
    p.add_argument("--concurrency", type=int, default=24)
    p.add_argument("--tail", action="store_true", help="also top up the last 25h over REST")
    p.set_defaults(func=cmd_download)

    p = sub.add_parser("coverage", help="audit what history is on disk")
    _common(p); _data_args(p)
    p.set_defaults(func=cmd_coverage)

    p = sub.add_parser("detect", help="build labelled spike events")
    _common(p); _data_args(p); _detect_args(p)
    p.add_argument("--no-label", action="store_true")
    p.add_argument("--entry", choices=["next_open", "spike_close"])
    p.set_defaults(func=cmd_detect)

    p = sub.add_parser("research", help="conditional vs baseline edge tables")
    _common(p); _data_args(p)
    p.add_argument("--horizon", type=int, default=15)
    p.add_argument("--no-baseline", action="store_true")
    p.add_argument("--baseline-samples", type=int, default=20_000)
    p.set_defaults(func=cmd_research)

    p = sub.add_parser("backtest", help="simulate trades with real costs")
    _common(p); _data_args(p); _cost_args(p); _exit_args(p)
    p.add_argument("--all-sides", action="store_true",
                   help="compare long/short/rule/contra")
    p.add_argument("--slip-sweep", nargs="?", const="0,0.002,0.005,0.01,0.02,0.05",
                   help="P&L across slippage assumptions; finds the breakeven slip_k")
    p.set_defaults(func=cmd_backtest)

    p = sub.add_parser("sweep", help="walk-forward parameter selection")
    _common(p); _data_args(p); _cost_args(p); _exit_args(p); _detect_args(p)
    p.add_argument("--folds", type=int, default=5)
    p.add_argument("--objective", default="pnl_per_day")
    p.add_argument("--min-trades", type=int, default=20)
    p.add_argument("--in-sample", action="store_true", help="also print the IS grid")
    p.add_argument("--detect-grid", help='JSON, e.g. \'{"ma_ratio_min":[10,25,50]}\'')
    p.add_argument("--exit-grid", help='JSON, e.g. \'{"tp_pct":[0.04,0.08]}\'')
    p.set_defaults(func=cmd_sweep)

    p = sub.add_parser("live", help="binance websocket scanner")
    _common(p); _detect_args(p)
    p.add_argument("--symbols")
    p.add_argument("--limit-symbols", type=int)
    p.add_argument("--min-elapsed", type=float, default=3.0,
                   help="ignore the first N seconds of a candle")
    p.add_argument("--realert-bars", type=int, default=5)
    p.add_argument("--webhook", help="POST alerts to this URL")
    p.set_defaults(func=cmd_live)

    p = sub.add_parser("live-ccxt", help="multi-exchange volume-delta scanner")
    _common(p); _detect_args(p)
    p.add_argument("--exchanges", default="bybit,okx,gate,mexc,bitget")
    p.add_argument("--market-type", default="swap", choices=["swap", "spot"])
    p.add_argument("--interval", type=float, default=5.0, help="poll seconds")
    p.add_argument("--fast-window", type=float, default=60.0,
                   help="seconds of flow treated as 'now'")
    p.add_argument("--baseline-window", type=float, default=1800.0,
                   help="seconds of flow used as the baseline rate")
    p.add_argument("--min-history", type=float, default=600.0,
                   help="warm-up seconds before any alert is allowed")
    p.add_argument("--webhook")
    p.set_defaults(func=cmd_live_ccxt)

    return ap


def main(argv=None):
    args = build_parser().parse_args(argv)
    _log(getattr(args, "verbose", False))
    args.func(args)


if __name__ == "__main__":
    main()
