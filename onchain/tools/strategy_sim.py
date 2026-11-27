#!/usr/bin/env python3
"""
strategy_sim.py — Evaluate snipe-then-exit strategies with REALISTIC costs.

PnL formula per trade:
  gross_ratio  = exit_mcap / entry_mcap
  net_ratio    = gross_ratio × (1 - buy_fee - buy_slip) × (1 - sell_fee - sell_slip)
  pnl_bnb      = size_bnb × net_ratio - size_bnb - gas_bnb
  pnl_pct      = pnl_bnb / size_bnb × 100

Default costs (editable via CLI):
  --fee-pct 1        four.meme 1% per side → 2% round-trip
  --slip-pct 1       ~1% slippage per side (0.03 BNB trade on 800M reserve)
  --gas-bnb 0.001    ~5 gwei × 200k gas × 2 tx (buy + sell)
  --size-bnb 0.03    position size

Exit rules:
  S_T          — exit at T seconds (ignore KOL)
  KOL_or_S_T   — follow KOL if arrived ≤ T (exit at entry + kol_capture × (peak-entry));
                 else exit at T seconds

Outputs:
  - console: per-strategy stats per week + pooled
  - --dump-txt FILE: per-token trade detail (tsv) for manual verification
"""
import argparse
import csv
import os
from typing import Optional

TIME_WINDOWS_SEC = [5, 10, 15, 30, 45, 60, 120]


def parse_f(v) -> Optional[float]:
    try:
        return float(v) if v not in (None, "") else None
    except (ValueError, TypeError):
        return None


def parse_i(v) -> Optional[int]:
    try:
        return int(v) if v not in (None, "") else None
    except (ValueError, TypeError):
        return None


def load_rows(week_dir: str) -> list:
    out = []
    for src, fname in [("kol", "kol_prices.csv"), ("dump", "dump_prices.csv")]:
        path = os.path.join(week_dir, fname)
        if not os.path.exists(path):
            continue
        with open(path) as f:
            for r in csv.DictReader(f):
                entry = parse_f(r.get("entry_mcap_usd"))
                if entry is None or entry <= 0:
                    continue
                row = {
                    "src":       src,
                    "token":     r["token_address"],
                    "dev":       r.get("dev_name", ""),
                    "kol_name":  r.get("first_kol_name", ""),
                    "entry_usd": entry,
                    "peak_usd":  parse_f(r.get("peak_mcap_usd")),
                    "secs_to_kol": parse_i(r.get("secs_to_kol")),
                    "migrated":  r.get("migrated", "0") == "1",
                }
                for t in TIME_WINDOWS_SEC:
                    row[f"mcap_t{t}"] = parse_f(r.get(f"mcap_t{t}s_usd"))
                out.append(row)
    return out


def exit_mcap_at(row: dict, t_sec: int) -> float:
    """Last known mcap at or before t_sec. Falls back to entry if nothing."""
    v = row.get(f"mcap_t{t_sec}")
    return v if v is not None else row["entry_usd"]


def trade_pnl(entry: float, exit_: float, size_bnb: float, bnb_usd: float,
              fee: float, slip: float, gas_bnb: float) -> dict:
    """
    Simulate one round-trip trade. Returns gross ratio, net ratio, PnL components.
    fee, slip are per-side fractions (e.g. 0.01 = 1%).
    """
    gross_ratio = exit_ / entry
    # friction: lose (fee + slip) on buy, lose (fee + slip) on sell — multiplicative
    net_ratio   = gross_ratio * (1 - fee - slip) * (1 - fee - slip)
    pnl_bnb     = size_bnb * net_ratio - size_bnb - gas_bnb
    pnl_pct     = pnl_bnb / size_bnb * 100
    return {
        "gross_ratio": gross_ratio,
        "net_ratio":   net_ratio,
        "pnl_bnb":     pnl_bnb,
        "pnl_usd":     pnl_bnb * bnb_usd,
        "pnl_pct":     pnl_pct,
    }


def simulate_strategy(rows: list, strategy: str, t_sec: int,
                      size_bnb: float, bnb_usd: float,
                      fee: float, slip: float, gas_bnb: float,
                      kol_capture: float, take_profit_x: Optional[float] = None) -> tuple:
    """
    Returns (stats_dict, per_token_detail_list).
    strategy: "timeout" or "kol_or_timeout"
    take_profit_x: if set, caps exit at entry × take_profit_x (realistic TP cap)
    """
    detail = []
    pnls_pct = []
    pnls_bnb = []
    for r in rows:
        kol_hit = (r["secs_to_kol"] is not None and r["secs_to_kol"] <= t_sec
                   and r["peak_usd"] is not None and strategy == "kol_or_timeout")
        if kol_hit:
            exit_ = r["entry_usd"] + kol_capture * (r["peak_usd"] - r["entry_usd"])
            exit_basis = f"KOL+{kol_capture:.0%}peak"
        else:
            exit_ = exit_mcap_at(r, t_sec)
            exit_basis = f"t={t_sec}s"
        # Apply take-profit cap: if exit would be above TP, we exit at TP instead
        if take_profit_x is not None and exit_ > r["entry_usd"] * take_profit_x:
            exit_ = r["entry_usd"] * take_profit_x
            exit_basis = f"TP@{take_profit_x}x"

        t = trade_pnl(r["entry_usd"], exit_, size_bnb, bnb_usd, fee, slip, gas_bnb)
        pnls_pct.append(t["pnl_pct"])
        pnls_bnb.append(t["pnl_bnb"])
        detail.append({
            "token": r["token"], "dev": r["dev"], "kol": r["kol_name"],
            "secs_to_kol": r["secs_to_kol"] if r["secs_to_kol"] is not None else "",
            "entry_usd": r["entry_usd"],
            "exit_usd": exit_,
            "exit_basis": exit_basis,
            "gross_pct": (t["gross_ratio"] - 1) * 100,
            "net_pnl_pct": t["pnl_pct"],
            "pnl_bnb": t["pnl_bnb"],
            "pnl_usd": t["pnl_usd"],
        })
    n = len(pnls_pct)
    if n == 0:
        return {"n": 0}, []
    s = sorted(pnls_pct)
    wins = sum(1 for x in pnls_pct if x > 0)
    stats = {
        "strategy": f"{'KOL_or_S' if strategy=='kol_or_timeout' else 'S'}_{t_sec}s",
        "n":        n,
        "mean_pct": sum(pnls_pct) / n,
        "med_pct":  s[n//2],
        "p25_pct":  s[n//4],
        "p75_pct":  s[3*n//4],
        "p90_pct":  s[int(n*0.9)],
        "win_rate": 100 * wins / n,
        "total_pnl_bnb": sum(pnls_bnb),
        "total_pnl_usd": sum(pnls_bnb) * bnb_usd,
        "capital_bnb":   size_bnb * n,
    }
    return stats, detail


def print_stats_table(title: str, stats_list: list):
    print(f"\n{title}")
    print(f"  {'strategy':<16} {'n':>5} {'mean%':>7} {'med%':>7} {'p75%':>7} {'p90%':>7} "
          f"{'win%':>6} {'BNB':>8} {'USD':>10}")
    print(f"  {'-'*82}")
    for s in stats_list:
        if s.get("n", 0) == 0:
            continue
        print(f"  {s['strategy']:<16} {s['n']:>5} {s['mean_pct']:>+6.2f} {s['med_pct']:>+6.2f} "
              f"{s['p75_pct']:>+6.2f} {s['p90_pct']:>+6.2f} "
              f"{s['win_rate']:>5.1f}% {s['total_pnl_bnb']:>+7.2f} {s['total_pnl_usd']:>+10,.0f}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--week", action="append",
                    help="ISO week (repeatable). Default: W14, W15, W16")
    ap.add_argument("--size-bnb",   type=float, default=0.03)
    ap.add_argument("--fee-pct",    type=float, default=1.0, help="per side (1%% default)")
    ap.add_argument("--slip-pct",   type=float, default=1.0, help="per side (1%% default)")
    ap.add_argument("--gas-bnb",    type=float, default=0.001, help="round-trip gas in BNB")
    ap.add_argument("--kol-capture", type=float, default=0.5)
    ap.add_argument("--take-profit-x", type=float, default=None,
                    help="Cap exit at entry × N (realistic TP). e.g. 3 = exit at 3x max")
    ap.add_argument("--bnb-usd",    type=float, default=640.0)
    ap.add_argument("--base",       default="/home/kyi/LuminaV2/onchain/data/weekly")
    ap.add_argument("--dump-txt",   help="write per-token detail to this file "
                                         "(for best strategy only)")
    ap.add_argument("--dump-strategy", default="KOL_or_S_15s",
                    help="strategy name for --dump-txt (default KOL_or_S_15s)")
    args = ap.parse_args()

    weeks = args.week or ["2026-W14", "2026-W15", "2026-W16"]
    fee  = args.fee_pct  / 100
    slip = args.slip_pct / 100

    print(f"=== Cost model ===")
    print(f"  size: {args.size_bnb} BNB   fee: {args.fee_pct}%/side   slip: {args.slip_pct}%/side"
          f"   gas: {args.gas_bnb} BNB round-trip   BNB=${args.bnb_usd}")
    print(f"  break-even gross move = {(1/((1-fee-slip)**2) - 1)*100:.2f}% + "
          f"gas({args.gas_bnb/args.size_bnb*100:.2f}%) = "
          f"{(1/((1-fee-slip)**2) - 1 + args.gas_bnb/args.size_bnb)*100:.2f}% per trade")
    print(f"  KOL-follow capture factor: {args.kol_capture}")

    # Simulate per week + pooled
    all_rows = []
    per_week = {}
    for w in weeks:
        rows = load_rows(os.path.join(args.base, w))
        all_rows.extend(rows)
        per_week[w] = rows
        k = sum(1 for r in rows if r["src"] == "kol")
        print(f"\n{w}: {len(rows)} tokens (kol={k}, dump={len(rows)-k})")

    strategies = [("timeout", t) for t in TIME_WINDOWS_SEC] + \
                 [("kol_or_timeout", t) for t in TIME_WINDOWS_SEC]

    # Per week
    for w, rows in per_week.items():
        all_stats = []
        for strat, t in strategies:
            st, _ = simulate_strategy(rows, strat, t, args.size_bnb, args.bnb_usd,
                                       fee, slip, args.gas_bnb, args.kol_capture,
                                       args.take_profit_x)
            all_stats.append(st)
        print_stats_table(f"=== {w} ===", all_stats)

    # Pooled
    all_stats = []
    best = None
    for strat, t in strategies:
        st, _ = simulate_strategy(all_rows, strat, t, args.size_bnb, args.bnb_usd,
                                   fee, slip, args.gas_bnb, args.kol_capture,
                                   args.take_profit_x)
        all_stats.append(st)
        if best is None or (st.get("total_pnl_bnb", -1e9) > best.get("total_pnl_bnb", -1e9)):
            best = st
    print_stats_table(f"=== POOLED ({', '.join(weeks)}) ===", all_stats)

    print(f"\n>>> BEST STRATEGY (pooled): {best['strategy']} | "
          f"mean={best['mean_pct']:+.2f}% | "
          f"total BNB={best['total_pnl_bnb']:+.2f} (${best['total_pnl_usd']:+,.0f}) | "
          f"win={best['win_rate']:.1f}% | "
          f"capital_deployed={best['capital_bnb']:.2f} BNB")
    print(f"    ROI over deployed capital: {best['total_pnl_bnb']/best['capital_bnb']*100:+.2f}%")

    # Dump per-token detail for one strategy
    if args.dump_txt:
        # Parse dump_strategy name: "KOL_or_S_15s" or "S_15s"
        name = args.dump_strategy
        if name.startswith("KOL_or_S_"):
            strat = "kol_or_timeout"
            t_sec = int(name[len("KOL_or_S_"):].rstrip("s"))
        elif name.startswith("S_"):
            strat = "timeout"
            t_sec = int(name[len("S_"):].rstrip("s"))
        else:
            print(f"ERROR: bad --dump-strategy {name}"); return

        # Rebuild detail across all rows with week tag
        all_detail = []
        for w, rows in per_week.items():
            _, det = simulate_strategy(rows, strat, t_sec, args.size_bnb, args.bnb_usd,
                                        fee, slip, args.gas_bnb, args.kol_capture,
                                        args.take_profit_x)
            for d in det:
                d["week"] = w
            all_detail.extend(det)

        with open(args.dump_txt, "w") as f:
            f.write(f"# Strategy: {name}   size={args.size_bnb}BNB   "
                    f"fee={args.fee_pct}%/side   slip={args.slip_pct}%/side   "
                    f"gas={args.gas_bnb}BNB   kol_capture={args.kol_capture}\n")
            f.write(f"# columns: week\ttoken\tdev\tkol\tsecs_to_kol\t"
                    f"entry_usd\texit_usd\texit_basis\tgross_pct\tnet_pnl_pct\tpnl_bnb\tpnl_usd\n")
            for d in all_detail:
                f.write(f"{d['week']}\t{d['token']}\t{d['dev']}\t{d['kol']}\t"
                        f"{d['secs_to_kol']}\t"
                        f"{d['entry_usd']:.2f}\t{d['exit_usd']:.2f}\t{d['exit_basis']}\t"
                        f"{d['gross_pct']:+.2f}\t{d['net_pnl_pct']:+.2f}\t"
                        f"{d['pnl_bnb']:+.6f}\t{d['pnl_usd']:+.2f}\n")
        print(f"\nPer-token detail for {name} written to {args.dump_txt} "
              f"({len(all_detail)} rows)")


if __name__ == "__main__":
    main()
