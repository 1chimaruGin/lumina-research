#!/usr/bin/env python3
"""
walk_forward_daily.py — Walk-forward backtest with daily retraining + 5-day window.

For each day D in range:
  Train:  tokens with create_time in [D-5 days, D-1 day]  → compute dev scores
  Test:   tokens from day D → apply filter (dev_score >= MIN) → simulate exit rules

No new RPC — uses existing weekly CSVs (kol_prices, dump_prices).

Usage:
  python3 tools/walk_forward_daily.py --from 2026-04-01 --to 2026-04-23
"""
import argparse
import csv
import json
import os
import sys
from collections import defaultdict, Counter
from datetime import datetime, timedelta, timezone

JST = timezone(timedelta(hours=9))
UTC = timezone.utc

# Scoring constants (match dev_kol_scorer.py)
MIN_KOL_WEIGHT_N      = 20
WASH_TRADE_MIN_TOKENS = 5
WASH_TRADE_SHARE      = 0.80
WASH_TRADE_CV         = 0.15
MIN_DEV_TOTAL_TOKENS  = 5

# Strategy (match live tracker)
MIN_DEV_SCORE   = 0.20
TAKE_PROFIT_X   = 5.0
STOP_LOSS_PCT   = 20.0

SIZE_BNB = 0.03
FEE, SLIP, GAS_BNB = 0.01, 0.01, 0.001
BSC_USD = 640.0  # approx for PnL reporting


def parse_f(v):
    try: return float(v) if v not in (None, "") else None
    except (ValueError, TypeError): return None


def parse_i(v):
    try: return int(v) if v not in (None, "") else None
    except (ValueError, TypeError): return None


def load_weekly_data(weeks: list[str]) -> list[dict]:
    """Load all KOL+dump tokens from the given weeks into a flat list."""
    rows = []
    for w in weeks:
        base = f"/home/kyi/LuminaV2/onchain/data/weekly/{w}"
        for fname, has_kol in [("kol_prices.csv", True), ("dump_prices.csv", False)]:
            p = os.path.join(base, fname)
            if not os.path.exists(p):
                continue
            with open(p) as f:
                for r in csv.DictReader(f):
                    # Parse create_time — format: "2026-04-19 13:56:12.000 UTC"
                    ts_str = r.get("create_time", "").replace(" UTC", "").split(".")[0]
                    try:
                        ts = datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
                    except ValueError:
                        continue
                    entry = parse_f(r.get("entry_mcap_usd"))
                    if not entry or entry <= 0:
                        continue
                    rows.append({
                        "token": r["token_address"],
                        "dev":   r["dev_name"],
                        "kol":   r.get("first_kol_name", "") if has_kol else "",
                        "has_kol": has_kol,
                        "create_time": ts,
                        "create_day_jst": (ts.astimezone(JST)).date(),
                        "entry_usd":   entry,
                        "peak_usd":    parse_f(r.get("peak_mcap_usd")),
                        "low_usd":     parse_f(r.get("low_mcap_usd")),
                        "final_usd":   parse_f(r.get("final_mcap_usd")),
                        "secs_to_kol": parse_i(r.get("secs_to_kol")),
                        "peak_mult":   parse_f(r.get("peak_mult")) if has_kol else None,
                        "final_drop_pct": parse_f(r.get("final_drop_pct")),
                        # time-windowed mcaps (for live-style exit simulation)
                        "mcap_t5":   parse_f(r.get("mcap_t5s_usd")),
                        "mcap_t10":  parse_f(r.get("mcap_t10s_usd")),
                        "mcap_t15":  parse_f(r.get("mcap_t15s_usd")),
                        "mcap_t30":  parse_f(r.get("mcap_t30s_usd")),
                        "mcap_t45":  parse_f(r.get("mcap_t45s_usd")),
                        "mcap_t60":  parse_f(r.get("mcap_t60s_usd")),
                        "mcap_t120": parse_f(r.get("mcap_t120s_usd")),
                        "uniq_buyers_t5":  parse_i(r.get("uniq_buyers_t5s")),
                        "uniq_buyers_t15": parse_i(r.get("uniq_buyers_t15s")),
                    })
    return rows


def median(lst):
    s = sorted(lst)
    n = len(s)
    return s[n//2] if n else 0.0


def compute_dev_scores(train_rows: list) -> dict:
    """
    Dev score = attract × med_pm × (1 - dump_rate). Respects wash-trade filter.
    """
    # Wash-trade detection
    kol_rows = [r for r in train_rows if r["has_kol"] and r["peak_mult"] is not None]
    washers = set()
    by_dev_kol = defaultdict(list)
    for r in kol_rows:
        by_dev_kol[r["dev"]].append(r)
    for dev, drows in by_dev_kol.items():
        if len(drows) < WASH_TRADE_MIN_TOKENS: continue
        kols = Counter(d["kol"] for d in drows)
        top_n = kols.most_common(1)[0][1]
        share = top_n / len(drows)
        if share < WASH_TRADE_SHARE: continue
        pms = [d["peak_mult"] for d in drows]
        cv = (max(pms) - min(pms)) / (sum(pms)/len(pms)) if sum(pms) else 0
        if cv <= WASH_TRADE_CV:
            washers.add(dev)

    # Build scores
    by_dev = defaultdict(list)
    for r in train_rows:
        if r["dev"] in washers: continue
        by_dev[r["dev"]].append(r)

    scores = {}
    for dev, drows in by_dev.items():
        n_tot = len(drows)
        if n_tot < MIN_DEV_TOTAL_TOKENS:
            continue
        n_kol = sum(1 for d in drows if d["has_kol"])
        attract = n_kol / n_tot
        kol_pms = [d["peak_mult"] for d in drows if d["has_kol"] and d["peak_mult"]]
        med_pm = median(kol_pms) if kol_pms else 1.0
        dump_rows = [d for d in drows if not d["has_kol"]]
        dump_big = sum(1 for d in dump_rows
                       if d["final_drop_pct"] is not None and d["final_drop_pct"] > 50)
        dump_rate = dump_big / len(dump_rows) if dump_rows else 0.0
        score = attract * med_pm * (1 - dump_rate)
        scores[dev] = {
            "n_total": n_tot, "n_kol": n_kol,
            "attract": attract, "med_pm": med_pm, "dump_rate": dump_rate,
            "score": score,
        }
    return scores


def simulate_exit(row: dict) -> tuple:
    """
    Apply live-style exit rules using time-windowed columns.
    Returns (exit_usd, reason).
    """
    entry = row["entry_usd"]
    secs_to_kol = row["secs_to_kol"]
    kol_arrived = lambda t: secs_to_kol is not None and secs_to_kol <= t

    # Checkpoints: 5, 10, 15, 30, 45, 60
    TERMINAL_T = 60
    NO_KOL_T   = 15

    for t in [5, 10, 15, 30, 45, 60]:
        mcap = row.get(f"mcap_t{t}") or entry
        ratio = mcap / entry
        buyers = row.get(f"uniq_buyers_t{t}")

        # SL
        if ratio <= 1 - STOP_LOSS_PCT / 100:
            return (mcap, f"SL{STOP_LOSS_PCT}%")
        # TP
        if ratio >= TAKE_PROFIT_X:
            return (entry * TAKE_PROFIT_X, f"TP{TAKE_PROFIT_X}x")
        # dead_buyers
        if t == 5 and buyers is not None and buyers < 2:
            return (mcap, "dead<2@5s")
        if t == 15 and buyers is not None and buyers < 5:
            return (mcap, "dead<5@15s")
        # no_kol exit
        if t >= NO_KOL_T and not kol_arrived(t):
            return (mcap, f"no_kol@{t}s")
        # terminal
        if t >= TERMINAL_T:
            return (mcap, f"terminal@{t}s")

    # If no checkpoint exit triggered (e.g. missing data), exit at final
    return (row.get("mcap_t60") or row.get("mcap_t30") or entry, "fallback")


def trade_pnl(entry_usd, exit_usd, bnb_usd) -> dict:
    gross = exit_usd / entry_usd
    net   = gross * (1 - FEE - SLIP) ** 2
    pnl_bnb = SIZE_BNB * net - SIZE_BNB - GAS_BNB
    return {
        "gross_pct": (gross - 1) * 100,
        "net_pct":   (net - 1) * 100,
        "pnl_bnb":   pnl_bnb,
        "pnl_usd":   pnl_bnb * bnb_usd,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="frm", default="2026-04-01",
                    help="Start date YYYY-MM-DD (JST)")
    ap.add_argument("--to",   dest="to_",  default="2026-04-23",
                    help="End date YYYY-MM-DD (JST) inclusive")
    ap.add_argument("--weeks", nargs="+",
                    default=["2026-W12", "2026-W13", "2026-W14", "2026-W15", "2026-W16"])
    ap.add_argument("--min-dev-score", type=float, default=MIN_DEV_SCORE)
    args = ap.parse_args()

    frm = datetime.strptime(args.frm, "%Y-%m-%d").date()
    to  = datetime.strptime(args.to_, "%Y-%m-%d").date()

    print(f"Walk-forward daily: {frm} → {to} (JST)")
    print(f"Training weeks loaded: {args.weeks}")
    print(f"Min dev score: {args.min_dev_score}")

    rows = load_weekly_data(args.weeks)
    print(f"Total tokens in dataset: {len(rows)}")

    # Group by JST day
    by_day = defaultdict(list)
    for r in rows:
        by_day[r["create_day_jst"]].append(r)
    print(f"Days with data: {min(by_day)} → {max(by_day)}  ({len(by_day)} days)\n")

    daily_results = []
    cum_pnl_bnb = 0.0
    cum_pnl_usd = 0.0
    cum_trades  = 0
    cum_wins    = 0

    print(f"{'day':<12} {'top_devs':<9} {'cands':>5} {'entered':>7} {'wins':>5} "
          f"{'win%':>6} {'day_pnl$':>9} {'cum_pnl$':>9}")
    print("-" * 80)

    current = frm
    while current <= to:
        # Training window: [current-5, current-1] JST
        train_end = current - timedelta(days=1)
        train_start = train_end - timedelta(days=4)  # inclusive = 5 days
        train_rows = []
        for d_offset in range(5):
            d = train_start + timedelta(days=d_offset)
            train_rows.extend(by_day.get(d, []))

        if len(train_rows) < 50:  # insufficient training data
            daily_results.append({"day": current, "note": "insufficient training"})
            current += timedelta(days=1)
            continue

        dev_scores = compute_dev_scores(train_rows)
        eligible_devs = {d: s for d, s in dev_scores.items()
                         if s["score"] >= args.min_dev_score}
        top_devs = sorted(eligible_devs.items(), key=lambda x: -x[1]["score"])[:20]

        # Test on current day
        test_rows = by_day.get(current, [])
        entered_rows = [r for r in test_rows if r["dev"] in eligible_devs]

        day_pnl_bnb = 0.0
        day_pnl_usd = 0.0
        day_trades = 0
        day_wins = 0
        exits = Counter()
        for r in entered_rows:
            exit_usd, reason = simulate_exit(r)
            if exit_usd is None:
                continue
            pnl = trade_pnl(r["entry_usd"], exit_usd, BSC_USD)
            day_trades += 1
            day_pnl_bnb += pnl["pnl_bnb"]
            day_pnl_usd += pnl["pnl_usd"]
            if pnl["pnl_bnb"] > 0: day_wins += 1
            exits[reason.split("@")[0].split("<")[0]] += 1

        cum_pnl_bnb += day_pnl_bnb
        cum_pnl_usd += day_pnl_usd
        cum_trades  += day_trades
        cum_wins    += day_wins

        top_devs_list = ",".join(d for d, s in top_devs[:5])  # show top 5
        print(f"{current.strftime('%Y-%m-%d')}   {len(eligible_devs):>4}/{len(dev_scores):<4} "
              f"{len(test_rows):>5} {day_trades:>7} {day_wins:>5} "
              f"{100*day_wins/day_trades if day_trades else 0:>5.1f}% "
              f"{day_pnl_usd:>+9.2f} {cum_pnl_usd:>+9.2f}")

        daily_results.append({
            "day": current,
            "train_n": len(train_rows),
            "eligible_devs": len(eligible_devs),
            "total_devs": len(dev_scores),
            "top_devs": [d for d, _ in top_devs],
            "cands": len(test_rows),
            "entered": day_trades,
            "wins": day_wins,
            "pnl_bnb": day_pnl_bnb,
            "pnl_usd": day_pnl_usd,
            "exits": dict(exits),
        })

        current += timedelta(days=1)

    # ── Summary ──────────────────────────────────────────────────────────────
    print("-" * 80)
    print(f"CUM       trades={cum_trades}  wins={cum_wins}  "
          f"win%={100*cum_wins/cum_trades if cum_trades else 0:.1f}%  "
          f"cum_pnl=${cum_pnl_usd:+.2f} ({cum_pnl_bnb:+.3f} BNB)")

    # Best/worst days
    profitable_days = [d for d in daily_results if d.get("entered", 0) > 0]
    if profitable_days:
        best = max(profitable_days, key=lambda x: x["pnl_usd"])
        worst = min(profitable_days, key=lambda x: x["pnl_usd"])
        print(f"\nBest day:  {best['day']}  ${best['pnl_usd']:+.2f} ({best['entered']} trades, {best['wins']} wins)")
        print(f"Worst day: {worst['day']}  ${worst['pnl_usd']:+.2f} ({worst['entered']} trades, {worst['wins']} wins)")

    # Avg top-dev count / day
    avgs = [len(d["top_devs"]) for d in profitable_days]
    if avgs:
        print(f"\nAvg top-devs per day (passing min_dev_score={args.min_dev_score}): "
              f"{sum(avgs)/len(avgs):.1f}  range [{min(avgs)}..{max(avgs)}]")

    # Dev stability: how often each dev appears in top-20
    dev_appearances = Counter()
    for d in profitable_days:
        for dev in d["top_devs"]:
            dev_appearances[dev] += 1
    print(f"\nMost consistent top-20 devs (appearances / {len(profitable_days)} days):")
    for dev, n in dev_appearances.most_common(15):
        print(f"  {dev:<6} {n:>3}/{len(profitable_days)} days ({100*n/len(profitable_days):.0f}%)")


if __name__ == "__main__":
    main()
