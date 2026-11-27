#!/usr/bin/env python3
"""
dev_kol_scorer.py — Score devs, KOLs, and (dev, KOL) pairs for snipe selectivity.

Methodology:
  1. KOL weight       = log(median_peak_mult[kol]) / log(global_median_peak_mult)
  2. Dev quality      = blend of KOL-attract-rate and KOL-token median peak mult,
                        penalized by dump-rate (on no-KOL tokens).
  3. Pair score       = Bayesian-smoothed dev×KOL median peak mult.
                        prior = dev_score × kol_weight (multiplicative prior);
                        posterior = weighted by observed n.

Train/test split:
  Train weeks compute the scores.
  Test week applies them: rank tokens by predicted score, measure actual peak_mult
  on top-N selected vs unfiltered baseline.

Usage:
  python3 tools/dev_kol_scorer.py --train 2026-W14 --train 2026-W15 --test 2026-W16
  python3 tools/dev_kol_scorer.py --train 2026-W14 --train 2026-W15 --train 2026-W16  # no test
"""
import argparse
import csv
import math
import os
from collections import defaultdict
from typing import Optional

FOUR_MEME_FEE = 0.01
NET_MULT = (1 - FOUR_MEME_FEE) ** 2

# Bayesian smoothing: sparse pairs with n < this fall back to prior
PAIR_SMOOTHING_PRIOR_N = 20  # "virtual" prior samples

# Data hygiene thresholds
MIN_KOL_WEIGHT_N      = 20    # KOLs with fewer samples get neutral weight 1.0
WASH_TRADE_MIN_TOKENS = 5     # don't flag devs with < this many KOL-hit tokens
WASH_TRADE_SHARE      = 0.80  # single-KOL concentration threshold
WASH_TRADE_CV         = 0.15  # peak-range / mean threshold (low CV = scripted)


def parse_f(v) -> Optional[float]:
    try: return float(v) if v not in (None, "") else None
    except (ValueError, TypeError): return None


def load_week(week_dir: str) -> dict:
    kol_rows, dump_rows = [], []
    with open(os.path.join(week_dir, "kol_prices.csv")) as f:
        for r in csv.DictReader(f):
            pm = parse_f(r.get("peak_mult"))
            if pm is None or pm <= 0:
                continue
            kol_rows.append({
                "token": r["token_address"], "dev": r["dev_name"],
                "kol": r["first_kol_name"], "peak_mult": pm,
                "entry_usd": parse_f(r.get("entry_mcap_usd")),
                "peak_usd":  parse_f(r.get("peak_mcap_usd")),
                "secs_to_kol": int(r["secs_to_kol"]) if r.get("secs_to_kol") else None,
            })
    with open(os.path.join(week_dir, "dump_prices.csv")) as f:
        for r in csv.DictReader(f):
            entry = parse_f(r.get("entry_mcap_usd"))
            if entry is None or entry <= 0:
                continue
            final_drop = parse_f(r.get("final_drop_pct"))
            dump_rows.append({
                "token": r["token_address"], "dev": r["dev_name"],
                "final_drop_pct": final_drop,  # positive = dump
                "entry_usd": entry,
                "peak_usd": parse_f(r.get("peak_mcap_usd")),
            })
    return {"kol": kol_rows, "dump": dump_rows}


# ── Scoring ─────────────────────────────────────────────────────────────────

def detect_wash_trade_devs(train_kol: list) -> set:
    """
    Flag devs likely wash-trading:
      - ≥ WASH_TRADE_MIN_TOKENS KOL-hit tokens
      - one KOL covers ≥ WASH_TRADE_SHARE of them
      - peak_mult range / mean ≤ WASH_TRADE_CV (suspiciously tight)
    """
    from collections import Counter
    by_dev = defaultdict(list)
    for r in train_kol:
        by_dev[r["dev"]].append(r)
    flagged = set()
    for dev, rows in by_dev.items():
        if len(rows) < WASH_TRADE_MIN_TOKENS:
            continue
        kol_counts = Counter(r["kol"] for r in rows)
        top_n = kol_counts.most_common(1)[0][1]
        share = top_n / len(rows)
        if share < WASH_TRADE_SHARE:
            continue
        pms = [r["peak_mult"] for r in rows]
        cv = (max(pms) - min(pms)) / (sum(pms) / len(pms))
        if cv <= WASH_TRADE_CV:
            flagged.add(dev)
    return flagged


def compute_kol_weights(train_kol: list) -> tuple[dict, float, dict]:
    """
    Per-KOL median peak_mult normalized to overall median.
    KOLs with n < MIN_KOL_WEIGHT_N get neutral weight 1.0 (insufficient data).
    Returns (weights, overall_median, per_kol_n_map).
    """
    by_kol = defaultdict(list)
    for r in train_kol:
        by_kol[r["kol"]].append(r["peak_mult"])
    all_pm = [r["peak_mult"] for r in train_kol]
    overall_med = _median(all_pm) if all_pm else 1.0
    weights = {}
    ns = {}
    for kol, pms in by_kol.items():
        ns[kol] = len(pms)
        if len(pms) < MIN_KOL_WEIGHT_N:
            weights[kol] = 1.0  # neutral — not enough data
        else:
            weights[kol] = _median(pms) / overall_med
    return weights, overall_med, ns


def compute_dev_scores(train_kol: list, train_dump: list) -> dict:
    """Per-dev score combining attract rate, token quality, dump rate."""
    all_kol = defaultdict(list)
    all_dump = defaultdict(list)
    for r in train_kol:
        all_kol[r["dev"]].append(r["peak_mult"])
    for r in train_dump:
        all_dump[r["dev"]].append(r.get("final_drop_pct"))

    scores = {}
    devs = set(all_kol.keys()) | set(all_dump.keys())
    for dev in devs:
        n_kol  = len(all_kol[dev])
        n_tot  = n_kol + len(all_dump[dev])
        if n_tot < 10:
            continue
        attract = n_kol / n_tot  # KOL hit rate
        med_pm  = _median(all_kol[dev]) if all_kol[dev] else 1.0
        drops   = [d for d in all_dump[dev] if d is not None]
        dump_rate = (sum(1 for d in drops if d > 50) / len(drops)) if drops else 0.0

        scores[dev] = {
            "n_total":   n_tot,
            "n_kol":     n_kol,
            "attract":   attract,
            "med_pm":    med_pm,
            "dump_rate": dump_rate,
            # Composite: higher is better
            "score":     attract * med_pm * (1 - dump_rate),
        }
    return scores


def compute_pair_scores(train_kol: list, dev_scores: dict, kol_weights: dict,
                        global_med_pm: float) -> dict:
    """
    Bayesian-smoothed (dev, kol) pair median peak_mult.
    prior = dev_med_pm × (kol_weight as multiplier on global_med_pm)
    posterior = (prior * prior_n + observed_sum) / (prior_n + observed_n)
    """
    by_pair = defaultdict(list)
    for r in train_kol:
        by_pair[(r["dev"], r["kol"])].append(r["peak_mult"])

    pair_scores = {}
    for (dev, kol), pms in by_pair.items():
        n = len(pms)
        observed_med = _median(pms)
        # Prior: dev_score's med_pm × (kol_weight)
        dev_med = dev_scores.get(dev, {}).get("med_pm", global_med_pm)
        kw = kol_weights.get(kol, 1.0)
        prior = dev_med * kw
        # Posterior: shrink observed toward prior for small n
        alpha = n / (n + PAIR_SMOOTHING_PRIOR_N)
        smoothed = alpha * observed_med + (1 - alpha) * prior
        pair_scores[(dev, kol)] = {
            "n": n, "observed_med": observed_med, "prior": prior,
            "smoothed": smoothed, "confidence": alpha,
        }
    return pair_scores


def _median(lst):
    s = sorted(lst)
    n = len(s)
    return s[n//2] if n else 0.0


# ── Out-of-sample evaluation ────────────────────────────────────────────────

def evaluate_on_test(test_kol: list, pair_scores: dict, dev_scores: dict,
                     kol_weights: dict, global_med_pm: float, top_pct_cuts=(10, 25, 50)):
    """
    For each test token, compute its predicted score using pair_scores (or prior for unseen).
    Rank and measure actual peak_mult at top X% cutoffs.
    """
    for r in test_kol:
        ps = pair_scores.get((r["dev"], r["kol"]))
        if ps:
            r["pred_score"] = ps["smoothed"]
        else:
            # Fallback prior
            dev_med = dev_scores.get(r["dev"], {}).get("med_pm", global_med_pm)
            kw = kol_weights.get(r["kol"], 1.0)
            r["pred_score"] = dev_med * kw

    ranked = sorted(test_kol, key=lambda x: -x["pred_score"])
    n = len(ranked)
    results = []
    for cut in top_pct_cuts:
        k = max(1, int(n * cut / 100))
        top = ranked[:k]
        pms = [r["peak_mult"] for r in top]
        results.append({
            "cut_pct": cut, "n_selected": k,
            "med_pm":   _median(pms),
            "mean_pm":  sum(pms) / k,
            "p90":      sorted(pms)[int(k*0.9)],
            "pct_2x":   100 * sum(1 for p in pms if p>=2) / k,
            "pct_5x":   100 * sum(1 for p in pms if p>=5) / k,
        })
    # Baseline = no filtering
    all_pms = [r["peak_mult"] for r in test_kol]
    baseline = {
        "cut_pct": "all", "n_selected": len(test_kol),
        "med_pm":   _median(all_pms),
        "mean_pm":  sum(all_pms) / len(test_kol),
        "p90":      sorted(all_pms)[int(len(test_kol)*0.9)],
        "pct_2x":   100 * sum(1 for p in all_pms if p>=2) / len(test_kol),
        "pct_5x":   100 * sum(1 for p in all_pms if p>=5) / len(test_kol),
    }
    return results, baseline


# ── Reporting ───────────────────────────────────────────────────────────────

def print_dev_table(dev_scores: dict, top_n=15):
    print(f"\n{'dev':<6} {'n_tot':>5} {'n_kol':>5} {'attract':>8} {'med_pm':>7} "
          f"{'dump%':>6} {'score':>7}")
    ranked = sorted(dev_scores.items(), key=lambda x: -x[1]["score"])[:top_n]
    for dev, s in ranked:
        print(f"{dev:<6} {s['n_total']:>5} {s['n_kol']:>5} {s['attract']:>8.3f} "
              f"{s['med_pm']:>7.2f} {s['dump_rate']*100:>5.1f}% {s['score']:>7.3f}")


def print_kol_table(kol_weights: dict, train_kol: list, global_med: float):
    by_kol = defaultdict(list)
    for r in train_kol:
        by_kol[r["kol"]].append(r["peak_mult"])
    print(f"\n{'kol':<5} {'n':>5} {'median':>7} {'weight':>7}  {'note':<20}")
    ranked = sorted(kol_weights.items(), key=lambda x: -x[1])
    for kol, w in ranked:
        n = len(by_kol[kol])
        note = "(neutral, n<20)" if n < MIN_KOL_WEIGHT_N else ""
        print(f"{kol:<5} {n:>5} {_median(by_kol[kol]):>7.2f} {w:>7.3f}  {note}")
    print(f"(global median = {global_med:.2f}, MIN_KOL_WEIGHT_N = {MIN_KOL_WEIGHT_N})")


def print_top_pairs(pair_scores: dict, top_n=20, min_n=5):
    print(f"\n{'dev':<6} {'kol':<4} {'n':>4} {'obs':>6} {'prior':>6} {'smooth':>7} "
          f"{'conf':>6}")
    ranked = [(k, v) for k, v in pair_scores.items() if v["n"] >= min_n]
    ranked.sort(key=lambda x: -x[1]["smoothed"])
    for (dev, kol), s in ranked[:top_n]:
        print(f"{dev:<6} {kol:<4} {s['n']:>4} {s['observed_med']:>6.2f} "
              f"{s['prior']:>6.2f} {s['smoothed']:>7.2f} {s['confidence']:>5.2f}")


def print_eval(results: list, baseline: dict):
    print(f"\n{'selection':<12} {'n':>6} {'med':>6} {'mean':>6} {'p90':>6} "
          f"{'≥2x%':>6} {'≥5x%':>6}")
    print(f"  {'-'*56}")
    print(f"  {'baseline':<10} {baseline['n_selected']:>6} "
          f"{baseline['med_pm']:>6.2f} {baseline['mean_pm']:>6.2f} "
          f"{baseline['p90']:>6.2f} {baseline['pct_2x']:>5.1f}% {baseline['pct_5x']:>5.1f}%")
    for r in results:
        lift_med = r["med_pm"] / baseline["med_pm"] - 1
        lift_5x  = r["pct_5x"] / baseline["pct_5x"] - 1 if baseline["pct_5x"] > 0 else 0
        print(f"  top{r['cut_pct']:>3}%    {r['n_selected']:>6} "
              f"{r['med_pm']:>6.2f} {r['mean_pm']:>6.2f} "
              f"{r['p90']:>6.2f} {r['pct_2x']:>5.1f}% {r['pct_5x']:>5.1f}%   "
              f"lift med:{lift_med:+.0%} 5x:{lift_5x:+.0%}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--train", action="append", required=True,
                    help="Train week (repeatable)")
    ap.add_argument("--test", help="Test week (optional, for out-of-sample)")
    ap.add_argument("--base", default="/home/kyi/LuminaV2/onchain/data/weekly")
    ap.add_argument("--min-pair-n", type=int, default=5,
                    help="Minimum samples to display a pair")
    ap.add_argument("--output-watchlist",
                    help="Write JSON watchlist (dev+kol+score ranked) for production")
    args = ap.parse_args()

    # Load training data
    train_kol, train_dump = [], []
    for w in args.train:
        wd = os.path.join(args.base, w)
        if not os.path.isdir(wd):
            print(f"MISSING: {wd}"); return
        data = load_week(wd)
        train_kol.extend(data["kol"]); train_dump.extend(data["dump"])
    print(f"=== Training on: {', '.join(args.train)} ===")
    print(f"  kol tokens: {len(train_kol)}    dump tokens: {len(train_dump)}    total: {len(train_kol)+len(train_dump)}")

    # Detect wash-trading and purge tainted samples before scoring
    washers = detect_wash_trade_devs(train_kol)
    if washers:
        before = len(train_kol)
        train_kol  = [r for r in train_kol  if r["dev"] not in washers]
        train_dump = [r for r in train_dump if r["dev"] not in washers]
        print(f"\n!!! WASH-TRADE DETECTION: removed {len(washers)} dev(s): "
              f"{sorted(washers)}  ({before-len(train_kol)} KOL samples purged)")

    # Compute scores on cleaned data
    kol_weights, global_med_pm, kol_ns = compute_kol_weights(train_kol)
    dev_scores = compute_dev_scores(train_kol, train_dump)
    pair_scores = compute_pair_scores(train_kol, dev_scores, kol_weights, global_med_pm)

    print("\n>>> KOL weights (normalized to global median)")
    print_kol_table(kol_weights, train_kol, global_med_pm)

    print("\n>>> Dev composite scores (top 15)")
    print_dev_table(dev_scores, top_n=15)

    print(f"\n>>> Top dev×KOL pairs (n ≥ {args.min_pair_n}, smoothed with prior_n={PAIR_SMOOTHING_PRIOR_N})")
    print_top_pairs(pair_scores, top_n=25, min_n=args.min_pair_n)

    # Out-of-sample evaluation
    if args.test:
        wd = os.path.join(args.base, args.test)
        data = load_week(wd)
        test_kol = data["kol"]
        print(f"\n=== TEST on: {args.test} ({len(test_kol)} KOL tokens) ===")
        results, baseline = evaluate_on_test(test_kol, pair_scores, dev_scores,
                                              kol_weights, global_med_pm)
        print_eval(results, baseline)

    # Watchlist JSON export
    if args.output_watchlist:
        import json
        watchlist = {
            "kol_weights": kol_weights,
            "dev_scores":  {d: {k: v for k, v in s.items() if isinstance(v, (int, float))}
                            for d, s in dev_scores.items()},
            "pair_scores": {f"{d}|{k}": v for (d, k), v in pair_scores.items()},
            "global_median_peak_mult": global_med_pm,
            "trained_on": args.train,
        }
        with open(args.output_watchlist, "w") as f:
            json.dump(watchlist, f, indent=2)
        print(f"\nWatchlist written to {args.output_watchlist}")


if __name__ == "__main__":
    main()
