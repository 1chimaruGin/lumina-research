#!/usr/bin/env python3
"""
Offline self-test — no network.

Builds a synthetic low-liquidity series with spikes injected at known bars,
then asserts that detection finds exactly those bars, that labelling is
look-ahead free, and that the backtest's exits and costs behave.

    ./.venv/bin/python scripts/selftest.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np
import pandas as pd

from vss.backtest import CostConfig, ExitConfig, simulate_trade, slippage_frac
from vss.backtest import run as bt_run
from vss.backtest import summarise
from vss.config import Config, DetectConfig
from vss.detect import add_features, detect_symbol, live_ratios
from vss.label import baseline_returns, label_events
from vss.research import edge_table

FAILURES: list[str] = []


def check(name: str, ok: bool, extra: str = ""):
    print(f"  {'PASS' if ok else 'FAIL'}  {name}{('  — ' + extra) if extra else ''}")
    if not ok:
        FAILURES.append(name)


def make_series(n=3000, spikes=(500, 1200, 2100), seed=1) -> pd.DataFrame:
    """Quiet random-walk pair with a fat volume bar + a pump at each spike index."""
    rng = np.random.default_rng(seed)
    px = 0.001 * np.exp(np.cumsum(rng.normal(0, 0.0008, n)))
    qv = rng.lognormal(mean=np.log(2_000), sigma=0.35, size=n)   # ~$2k/min baseline

    for s in spikes:
        qv[s] = 400_000.0                       # 200x the baseline
        px[s:] *= 1.10                          # and a 10% step up

    o = px.copy()
    c = px * (1 + rng.normal(0, 0.0004, n))
    h = np.maximum(o, c) * (1 + abs(rng.normal(0, 0.0006, n)))
    l = np.minimum(o, c) * (1 - abs(rng.normal(0, 0.0006, n)))
    for s in spikes:
        c[s] = o[s] * 1.08
        h[s] = c[s] * 1.01
        l[s] = o[s] * 0.995

    ts = 1_700_000_000_000 + np.arange(n) * 60_000
    return pd.DataFrame({
        "ts": ts, "open": o, "high": h, "low": l, "close": c,
        "volume": qv / px, "quote_volume": qv,
        "trades": (qv / 50).astype(int),
        "taker_buy_quote": qv * 0.72,
    })


def main() -> int:
    spikes = (500, 1200, 2100)
    df = make_series(spikes=spikes)
    frames = {"TESTUSDT": df}
    cfg = Config()
    cfg.detect = DetectConfig(ma_window=30, prev_ratio_min=8.0, ma_ratio_min=10.0,
                              min_spike_quote_vol=50_000, min_base_quote_vol=500,
                              cooldown_bars=60)

    print("\n[1] features")
    f = add_features(df, cfg.detect)
    check("no look-ahead in baseline",
          bool(np.isnan(f["base_ma"].iloc[cfg.detect.ma_window - 1])
               and np.isfinite(f["base_ma"].iloc[cfg.detect.ma_window])),
          "base_ma undefined until ma_window prior bars exist")
    check("ma_ratio excludes the current bar",
          abs(f["base_ma"].iloc[600] - df["quote_volume"].iloc[570:600].mean()) < 1e-6)
    check("spike bar ratio is large", f["ma_ratio"].iloc[500] > 50,
          f"ma_ratio={f['ma_ratio'].iloc[500]:.1f}")
    check("taker share computed", abs(f["taker_buy_share"].iloc[10] - 0.72) < 1e-9)

    print("\n[2] detection")
    ev = detect_symbol(df, "TESTUSDT", cfg.detect)
    found = sorted(ev["bar"].tolist())
    check("finds exactly the injected spikes", found == list(spikes), f"found {found}")

    loose = DetectConfig(**{**cfg.detect.__dict__, "min_spike_quote_vol": 0.0,
                            "ma_ratio_min": 3.0, "prev_ratio_min": 3.0})
    check("dollar floor removes junk",
          len(detect_symbol(df, "T", loose)) > len(ev),
          f"{len(detect_symbol(df, 'T', loose))} without floor vs {len(ev)} with")

    cd = DetectConfig(**{**cfg.detect.__dict__, "cooldown_bars": 5000})
    check("cooldown collapses clustered hits", len(detect_symbol(df, "T", cd)) == 1)

    print("\n[3] labelling")
    lab = label_events(ev, frames, horizons=(1, 5, 15), entry="next_open")
    check("all events labelled", len(lab) == len(ev))
    e0 = lab.iloc[0]
    check("entry is the next bar's open",
          abs(e0["entry_price"] - df["open"].iloc[int(e0["bar"]) + 1]) < 1e-12)
    check("mfe >= fwd_ret >= mae", bool(
        (lab["mfe_15"] >= lab["fwd_ret_15"] - 1e-9).all()
        and (lab["fwd_ret_15"] >= lab["mae_15"] - 1e-9).all()))
    tail = detect_symbol(df.iloc[:510], "T", cfg.detect)
    check("censored events are dropped, not zero-filled",
          len(label_events(tail, {"T": df.iloc[:510]}, horizons=(15,))) == 0,
          "spike at bar 500 has <15 bars of future in a 510-bar frame")

    print("\n[4] costs")
    cost = CostConfig(notional_usd=200.0, slip_k=0.05, taker_fee_bps=5.0)
    thin = slippage_frac(200, 1_000, cost)
    deep = slippage_frac(200, 1_000_000, cost)
    check("slippage rises as the book thins", thin > deep,
          f"$1k bar {thin*1e4:.0f}bps vs $1M bar {deep*1e4:.0f}bps")
    check("slippage capped", slippage_frac(1e9, 1.0, cost) <= cost.slip_cap_bps * 1e-4 + 1e-12)

    print("\n[5] backtest")
    ex = ExitConfig(side="long", tp_pct=0.05, sl_pct=0.02, max_hold_bars=30)
    t = simulate_trade(df, spikes[0], 1, ex, cost)
    check("trade simulated", t is not None)
    check("exit reason is legal", t["reason"] in ("tp", "sl", "trail", "timeout"), t["reason"])
    check("net = gross - fees", abs(t["net_ret"] - (t["gross_ret"] - 2 * 5e-4)) < 1e-12)
    check("exit is at or after entry bar", t["exit_bar"] >= t["entry_bar"])

    tight = simulate_trade(df, spikes[0], 1, ExitConfig(side="long", tp_pct=0.5,
                                                        sl_pct=0.0005, max_hold_bars=30), cost)
    check("a 5bp stop gets hit", tight["reason"] == "sl", tight["reason"])

    # With costs switched off, a long and a short over the same bars must mirror.
    free = CostConfig(notional_usd=200.0, slip_k=0.0, slip_floor_bps=0.0, taker_fee_bps=0.0)
    hold = ExitConfig(side="long", tp_pct=0.0, sl_pct=0.0, max_hold_bars=30)
    lg = simulate_trade(df, spikes[0], 1, hold, free)
    sh = simulate_trade(df, spikes[0], -1, hold, free)
    check("long/short mirror when costs are zero",
          abs(lg["gross_ret"] + sh["gross_ret"]) < 1e-12,
          f"{lg['gross_ret']:+.5f} vs {sh['gross_ret']:+.5f}")

    # …and with costs on, BOTH sides lose: you enter into the fat spike bar but
    # exit into the thin bar after it. This is the whole risk of the strategy.
    lg_c = simulate_trade(df, spikes[0], 1, hold, cost)
    sh_c = simulate_trade(df, spikes[0], -1, hold, cost)
    check("thin-book exit costs more than the move",
          lg_c["gross_ret"] < 0 and sh_c["gross_ret"] < 0,
          f"exit impact {lg_c['slip_out_bps']:.0f}bps vs entry {lg_c['slip_in_bps']:.0f}bps")

    trades = bt_run(ev, frames, ex, cost)
    stats = summarise(trades, "selftest")
    check("portfolio ran", stats["n"] == len(ev), f"{stats['n']} trades")
    check("pnl scales with notional",
          abs(trades["pnl_usd"].sum() - trades["net_ret"].sum() * 200) < 1e-6)

    cap = bt_run(ev, frames, ExitConfig(side="long", tp_pct=0.0, sl_pct=0.0,
                                        max_hold_bars=2000), cost, max_concurrent=1)
    check("max_concurrent blocks overlaps", len(cap) < len(ev), f"{len(cap)} of {len(ev)}")

    print("\n[6] research")
    base = baseline_returns(frames, horizons=(1, 5, 15), n_samples=500)
    tbl = edge_table(lab, base, horizons=(1, 5, 15))
    check("edge table has lift + t-stat",
          {"lift", "t_stat"}.issubset(tbl.columns) and len(tbl) == 3)

    print("\n[7] ccxt delta scanner")
    from vss.live_ccxt import DeltaState

    # Exchanges cache the 24h ticker, so a 5s poll returns dv=0 most cycles and
    # flushes the real number occasionally. Time-weighted rates must be immune
    # to that; per-sample averaging is not (it was reporting 1000x on quiet
    # pairs before this was fixed).
    # A perfectly STEADY $12/min stream, delivered in bursts because the ticker
    # only flushes every 5th poll. This must NOT look like a spike.
    st = DeltaState()
    t0 = 1_000_000.0
    for i in range(120):                     # 600s of history
        dv = 5.0 if i % 5 == 4 else 0.0      # $5 per 25s == $12/min
        st.add(t0 + i * 5, dv, 1800.0)
    now = t0 + 119 * 5

    slow, _ = st.rate(now, 1800.0)
    fast0, _ = st.rate(now, 60.0)
    check("baseline recovers the true rate through cache bursts",
          abs(slow - 12.0) < 1.5, f"{slow:.1f}/min for a true $12/min stream")
    check("steady stream does not look like a spike",
          0.5 < fast0 / slow < 2.0, f"fast/slow = {fast0/slow:.2f}x")

    # The old approach compared ONE poll sample against that average. The final
    # poll is a flush, so it reported a multi-x "spike" on a flat stream — this
    # is what produced 1000x alerts on quiet pairs live.
    single_sample_rate = 5.0 * 60.0 / 5.0
    check("single-sample comparison would false-alarm here",
          single_sample_rate / slow >= 4.0,
          f"{single_sample_rate/slow:.1f}x on a stream that never changed")

    for i in range(12):                      # a real 10x burst in the last 60s
        st.add(now + i * 5, 50.0, 1800.0)
    now2 = now + 11 * 5
    fast, span = st.rate(now2, 60.0)
    slow2, _ = st.rate(now2, 1800.0)
    check("burst shows up as a large fast/slow ratio", fast / slow2 > 5.0,
          f"fast {fast:.0f}/min vs base {slow2:.0f}/min = {fast/slow2:.1f}x")
    check("window trimming keeps the deque bounded", len(st.samples) <= 132)

    print("\n[8] live/offline parity")
    win = df["quote_volume"].iloc[470:500].tolist()
    r = live_ratios(win, float(df["quote_volume"].iloc[500]), 30)
    check("live ma_ratio matches offline",
          abs(r["ma_ratio"] - f["ma_ratio"].iloc[500]) < 1e-9,
          f"live {r['ma_ratio']:.4f} vs offline {f['ma_ratio'].iloc[500]:.4f}")
    check("live prev_ratio matches offline",
          abs(r["prev_ratio"] - f["prev_ratio"].iloc[500]) < 1e-9)

    print()
    if FAILURES:
        print(f"{len(FAILURES)} FAILED: {', '.join(FAILURES)}")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
