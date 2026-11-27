#!/usr/bin/env python3
"""
strategy_sim_v2.py — Progressive entry/exit simulator with correct information boundaries.

Information model (respects live-trading constraints):
  PRE-ENTRY (at block +1, right after dev buy):
    available: dev name, dev historical score (from train set), token contract
    NOT available: KOL future arrival, unique buyer count, future mcap
  AT EACH CHECKPOINT t in [5,10,15,30,45,60,120]s:
    available: mcap at t, uniq_buyers at t, which KOL joined by t (if any)
    NOT available: future peak, future KOL, future mcap

Strategy:
  ENTRY FILTER:   snipe if dev_score >= min_dev_score (from train data)
  EXIT LOOP: walk forward checkpoints; apply rules in priority:
    1. Stop loss:      mcap_now / entry <= 1 - stop_loss_pct
    2. Take profit:    mcap_now / entry >= take_profit_x
    3. Dead-token kill: uniq_buyers < min_buyers_at_{t}
    4. No-KOL exit:    not kol_arrived AND t >= no_kol_exit_t
    5. KOL hold extend: if kol_arrived with strong KOL, continue past no_kol_exit_t
    6. Terminal:       exit at t = terminal_t

Cost model (same as strategy_sim.py):
  fee 1%/side + slip 1%/side + gas 0.001 BNB round-trip

Usage:
  python3 tools/strategy_sim_v2.py --train W01..W14 --test W15 W16 \
    --min-dev-score 0.3 --take-profit-x 3 --stop-loss-pct 20 --min-buyers-30s 3
"""
import argparse
import csv
import os
import json
from collections import defaultdict
from typing import Optional

TIME_WINDOWS_SEC = [5, 10, 15, 30, 45, 60, 120]
FEE = 0.01
SLIP = 0.01
GAS_BNB = 0.001
SIZE_BNB = 0.03


def parse_f(v) -> Optional[float]:
    try: return float(v) if v not in (None, "") else None
    except (ValueError, TypeError): return None


def parse_i(v) -> Optional[int]:
    try: return int(v) if v not in (None, "") else None
    except (ValueError, TypeError): return None


def load_week(week_dir: str) -> dict:
    kol, dump = [], []
    k_path = os.path.join(week_dir, "kol_prices.csv")
    d_path = os.path.join(week_dir, "dump_prices.csv")
    if os.path.exists(k_path):
        with open(k_path) as f:
            for r in csv.DictReader(f):
                entry = parse_f(r.get("entry_mcap_usd"))
                if entry is None or entry <= 0: continue
                kol.append(_mk_row(r, entry, src="kol"))
    if os.path.exists(d_path):
        with open(d_path) as f:
            for r in csv.DictReader(f):
                entry = parse_f(r.get("entry_mcap_usd"))
                if entry is None or entry <= 0: continue
                dump.append(_mk_row(r, entry, src="dump"))
    return {"kol": kol, "dump": dump}


def _mk_row(r, entry, src):
    row = {
        "src": src, "token": r["token_address"], "dev": r["dev_name"],
        "kol": r.get("first_kol_name", ""),
        "secs_to_kol": parse_i(r.get("secs_to_kol")),
        "entry_usd": entry,
    }
    for t in TIME_WINDOWS_SEC:
        row[f"mcap_t{t}"]    = parse_f(r.get(f"mcap_t{t}s_usd"))
        row[f"buyers_t{t}"]  = parse_i(r.get(f"uniq_buyers_t{t}s"))
    return row


# ── Entry filter ────────────────────────────────────────────────────────────

def compute_dev_scores(train_rows: list) -> dict:
    """
    Dev score = attract × med_pm_kol × (1 - dump_rate), EV-style.
    Uses only pre-entry observable features (dev identity).
    """
    by_dev_kol = defaultdict(list)
    by_dev_all = defaultdict(int)
    by_dev_dump_big = defaultdict(int)
    by_dev_dump_tot = defaultdict(int)
    for r in train_rows:
        by_dev_all[r["dev"]] += 1
        if r["src"] == "kol":
            # need peak_mult from full scan for KOL rows — approximate via mcap_t120 / entry
            pm = r.get(f"mcap_t120") / r["entry_usd"] if r.get(f"mcap_t120") else 1.0
            by_dev_kol[r["dev"]].append(pm)
        else:
            by_dev_dump_tot[r["dev"]] += 1
            final = r.get(f"mcap_t120")
            if final and r["entry_usd"] and (r["entry_usd"] - final) / r["entry_usd"] > 0.5:
                by_dev_dump_big[r["dev"]] += 1

    scores = {}
    for dev, n_tot in by_dev_all.items():
        if n_tot < 10: continue
        n_kol = len(by_dev_kol[dev])
        attract = n_kol / n_tot
        med_pm = _median(by_dev_kol[dev]) if by_dev_kol[dev] else 1.0
        dump_rate = (by_dev_dump_big[dev] / by_dev_dump_tot[dev]
                     if by_dev_dump_tot[dev] else 0.0)
        scores[dev] = {
            "n_total": n_tot, "n_kol": n_kol,
            "attract": attract, "med_pm": med_pm, "dump_rate": dump_rate,
            "score": attract * med_pm * (1 - dump_rate),
        }
    return scores


def _median(lst):
    s = sorted(lst)
    n = len(s)
    return s[n//2] if n else 0.0


# ── Progressive exit simulator ──────────────────────────────────────────────

def simulate_exit(row: dict, rules: dict) -> tuple:
    """
    Walk checkpoints, apply rules. Returns (exit_t_sec, exit_mcap, exit_reason).
    'rules' dict keys:
      take_profit_x      → exit if mcap/entry >= this
      stop_loss_pct      → exit if mcap/entry <= 1 - pct/100
      min_buyers_5s, _10s, _15s, _30s, _60s → dead-token kill thresholds
      no_kol_exit_t      → exit if KOL not arrived AND t >= this
      terminal_t         → exit at this time if still holding (must be in TIME_WINDOWS_SEC)
      kol_weights        → {kol: weight} — strong KOL (≥1.3) extends hold past no_kol_exit
    """
    entry = row["entry_usd"]
    secs_to_kol = row["secs_to_kol"]
    kol_name = row["kol"]
    kol_weights = rules.get("kol_weights", {})
    terminal_t = rules.get("terminal_t", 120)

    for t_sec in TIME_WINDOWS_SEC:
        if t_sec > terminal_t:
            break
        mcap = row.get(f"mcap_t{t_sec}")
        buyers = row.get(f"buyers_t{t_sec}")
        kol_arrived = (secs_to_kol is not None and secs_to_kol <= t_sec)
        strong_kol = (kol_arrived and kol_weights.get(kol_name, 1.0) >= 1.3)

        if mcap is None:
            mcap = entry  # no events by this time — treat as flat

        ratio = mcap / entry

        # Rule 1: stop loss
        slp = rules.get("stop_loss_pct")
        if slp is not None and ratio <= 1 - slp / 100:
            return (t_sec, mcap, f"SL{slp}%")

        # Rule 2: take profit
        tp = rules.get("take_profit_x")
        if tp is not None and ratio >= tp:
            return (t_sec, entry * tp, f"TP{tp}x")  # capped exit

        # Rule 3: dead-token kill (minimum buyers at checkpoint)
        min_key = f"min_buyers_{t_sec}s"
        if min_key in rules and buyers is not None:
            if buyers < rules[min_key]:
                return (t_sec, mcap, f"dead_buyers<{rules[min_key]}@{t_sec}s")

        # Rule 4: no-KOL exit (unless strong KOL signal unlocks extended hold)
        no_kol_t = rules.get("no_kol_exit_t")
        if (no_kol_t is not None and t_sec >= no_kol_t
                and not kol_arrived and not strong_kol):
            return (t_sec, mcap, f"no_kol@{t_sec}s")

    # Terminal: exit at terminal_t
    mcap = row.get(f"mcap_t{terminal_t}")
    if mcap is None:
        mcap = entry
    return (terminal_t, mcap, f"terminal@{terminal_t}s")


def trade_pnl_bnb(entry_usd: float, exit_usd: float, bnb_usd: float) -> float:
    gross_ratio = exit_usd / entry_usd
    net_ratio   = gross_ratio * (1 - FEE - SLIP) ** 2
    return SIZE_BNB * net_ratio - SIZE_BNB - GAS_BNB


# ── Main evaluation ─────────────────────────────────────────────────────────

def evaluate(test_rows: list, dev_scores: dict, rules: dict,
             min_dev_score: float, bnb_usd: float) -> dict:
    """Apply entry filter + exit simulator, return aggregate stats."""
    entered = []
    for r in test_rows:
        if min_dev_score is not None:
            ds = dev_scores.get(r["dev"], {}).get("score", 0.0)
            if ds < min_dev_score:
                continue
        entered.append(r)

    pnls_bnb = []
    exits_by_reason = defaultdict(int)
    for r in entered:
        t, exit_mcap, reason = simulate_exit(r, rules)
        pnl = trade_pnl_bnb(r["entry_usd"], exit_mcap, bnb_usd)
        pnls_bnb.append(pnl)
        exits_by_reason[reason.split("@")[0].split("<")[0]] += 1

    if not pnls_bnb:
        return {"n": 0}
    n = len(pnls_bnb)
    total = sum(pnls_bnb)
    wins = sum(1 for p in pnls_bnb if p > 0)
    s = sorted(pnls_bnb)
    return {
        "n_considered": len(test_rows),
        "n_entered": n,
        "entry_rate": n / len(test_rows),
        "mean_bnb":   total / n,
        "total_bnb":  total,
        "total_usd":  total * bnb_usd,
        "win_rate":   wins / n,
        "med_bnb":    s[n//2],
        "exits":      dict(exits_by_reason),
    }


def print_result(label: str, r: dict):
    if r.get("n", None) == 0:
        print(f"{label:<30} — no trades"); return
    print(f"{label:<30}  entered={r['n_entered']:>4}/{r['n_considered']:<4} "
          f"({r['entry_rate']*100:>4.0f}%)  "
          f"mean={r['mean_bnb']*1000:+6.2f}mBNB  "
          f"tot={r['total_bnb']:+7.2f}BNB  "
          f"(${r['total_usd']:+8,.0f})  win={r['win_rate']*100:>4.1f}%")


# ── CLI ─────────────────────────────────────────────────────────────────────

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--train", nargs="+", required=True)
    ap.add_argument("--test",  nargs="+", required=True)
    ap.add_argument("--base",  default="/home/kyi/LuminaV2/onchain/data/weekly")
    ap.add_argument("--bnb-usd", type=float, default=640.0)
    ap.add_argument("--min-dev-score", type=float, default=None,
                    help="Minimum dev score to snipe (None = no filter)")
    ap.add_argument("--take-profit-x",  type=float, default=None)
    ap.add_argument("--stop-loss-pct",  type=float, default=None)
    ap.add_argument("--min-buyers-5s",  type=int, default=None)
    ap.add_argument("--min-buyers-10s", type=int, default=None)
    ap.add_argument("--min-buyers-15s", type=int, default=None)
    ap.add_argument("--min-buyers-30s", type=int, default=None)
    ap.add_argument("--min-buyers-60s", type=int, default=None)
    ap.add_argument("--no-kol-exit-t",  type=int, default=None)
    ap.add_argument("--terminal-t",     type=int, default=60,
                    help="Max hold time (default 60s)")
    args = ap.parse_args()

    # Load
    train_rows, test_rows = [], []
    for w in args.train:
        d = load_week(os.path.join(args.base, w))
        train_rows.extend(d["kol"]); train_rows.extend(d["dump"])
    for w in args.test:
        d = load_week(os.path.join(args.base, w))
        test_rows.extend(d["kol"]); test_rows.extend(d["dump"])
    print(f"Train: {', '.join(args.train)}  ({len(train_rows)} tokens)")
    print(f"Test:  {', '.join(args.test)}  ({len(test_rows)} tokens)")

    # Dev scores from train
    dev_scores = compute_dev_scores(train_rows)
    print(f"\nDev scores computed: {len(dev_scores)} devs  "
          f"(top 5: {sorted(dev_scores.items(), key=lambda x: -x[1]['score'])[:5]})")

    # Build rules
    rules = {"terminal_t": args.terminal_t}
    for k in ["take_profit_x", "stop_loss_pct", "no_kol_exit_t",
              "min_buyers_5s", "min_buyers_10s", "min_buyers_15s",
              "min_buyers_30s", "min_buyers_60s"]:
        v = getattr(args, k.replace("-", "_"), None)
        if v is not None:
            rules[k] = v

    print(f"\nRules: {json.dumps({k: v for k, v in rules.items() if k != 'kol_weights'})}")
    print(f"Entry filter: min_dev_score = {args.min_dev_score}")

    # Baseline: no filter, exit at 15s
    baseline_rules = {"terminal_t": 15}
    print("\n=== BASELINE: no entry filter, exit at 15s ===")
    r = evaluate(test_rows, dev_scores, baseline_rules, None, args.bnb_usd)
    print_result("baseline_exit_15s", r)

    # User-specified rules
    print("\n=== YOUR STRATEGY ===")
    r = evaluate(test_rows, dev_scores, rules, args.min_dev_score, args.bnb_usd)
    print_result("your_strategy", r)
    if r.get("n_entered", 0) > 0:
        print(f"  Exit reasons: {r['exits']}")


if __name__ == "__main__":
    main()
