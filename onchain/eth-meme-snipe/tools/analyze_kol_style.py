"""
analyze_kol_style.py — deep behavioral analysis of priority KOLs.

Output: data/kol_style_analysis.md (human-readable report)
        data/kol_trade_timeline.jsonl (one record per trade event)

Focus: A, D, I (per user request). C included for comparison.

Computes:
  1. Trade frequency / volume per KOL
  2. Holding time per token (in→out gap)
  3. Re-entry behavior (multiple cycles per token)
  4. Token age at first KOL buy (recency preference)
  5. Token name / theme patterns
  6. Co-trade sequence: who enters first when multiple KOLs converge
  7. Time-of-day / day-of-week activity
"""
import csv, json, sys
from collections import defaultdict, Counter
from datetime import datetime, timezone, timedelta
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "kol_token_flow.jsonl"
TOKENS = ROOT / "data" / "kol_tokens_identified.csv"
LAUNCH = ROOT / "data" / "kol_token_launch.csv"
OUT_MD = ROOT / "data" / "kol_style_analysis.md"

# ETH ~12s/block; rough block→date mapping based on current scan window
# We'll use block numbers as proxy time; convert to seconds via *12.

PRIORITY = ("A", "D", "I", "C")  # C kept for comparison


def load_events():
    """Per-KOL, per-token, list of (block, dir) sorted."""
    by_kol = defaultdict(lambda: defaultdict(list))  # kol → token → [(block, dir)]
    n = 0
    for line in open(RAW):
        e = json.loads(line)
        by_kol[e["kol"]][e["token"]].append((e["block"], e["dir"]))
        n += 1
    for kol in by_kol:
        for t in by_kol[kol]:
            by_kol[kol][t].sort()
    print(f"Loaded {n:,} events across {sum(len(v) for v in by_kol.values()):,} (KOL,token) pairs")
    return by_kol


def load_token_meta():
    meta = {}
    for r in csv.DictReader(open(TOKENS)):
        meta[r["token"]] = {
            "symbol": r["symbol"],
            "name":   r["name"],
            "decimals": int(r["decimals"]) if r["decimals"] else 18,
            "kols":   r["kols"],
            "kol_count": int(r["kol_count"]),
            "swaps":  int(r["swaps"]),
        }
    return meta


def load_launch():
    launch = {}
    for r in csv.DictReader(open(LAUNCH)):
        if r.get("launch_block"):
            try: launch[r["token"]] = int(r["launch_block"])
            except: pass
    return launch


def cycles_per_token(events):
    """Count buy-sell cycles per token. A cycle = a 'in' followed by an 'out'.
    Returns list of dicts: [{first_in, last_out, n_in, n_out, is_complete}]"""
    cycles = []
    state = "flat"   # flat → has bought; held → has sold
    cur = None
    for blk, d in events:
        if d == "in":
            if state == "flat":
                cur = {"first_in": blk, "n_in": 1, "n_out": 0, "last_out": None}
                state = "held"
            else:
                cur["n_in"] += 1
        else:  # out
            if state == "held":
                cur["n_out"] += 1
                cur["last_out"] = blk
                # Don't immediately close — could re-buy. But if next event is 'in' beyond a gap,
                # treat as new cycle. Simpler: only close cycle when held->flat transitions are clear.
                # For now, accumulate while in 'held'.
            # Out without prior in (sells from prior balance): ignore
    if cur:
        cycles.append(cur)
    return cycles


def hold_time_blocks(events):
    """Approximate hold time: blocks between FIRST 'in' and LAST 'out' (or current block).
    Returns blocks held, or None if never sold."""
    first_in = next((b for b, d in events if d == "in"), None)
    last_out = max((b for b, d in events if d == "out"), default=None)
    if first_in is None: return None
    if last_out is None or last_out < first_in:
        return None  # still holding (or only sells)
    return last_out - first_in


def per_kol_profile(by_kol, meta, launch):
    profile = {}
    for kol in PRIORITY:
        if kol not in by_kol: continue
        kol_data = by_kol[kol]
        n_tokens = len(kol_data)
        n_events = sum(len(evs) for evs in kol_data.values())
        n_buys  = sum(sum(1 for _, d in evs if d == "in")  for evs in kol_data.values())
        n_sells = sum(sum(1 for _, d in evs if d == "out") for evs in kol_data.values())

        # Hold times across tokens
        holds = []
        n_complete_cycles = 0
        n_still_holding = 0
        for tok, evs in kol_data.items():
            h = hold_time_blocks(evs)
            if h is not None:
                holds.append(h)
                n_complete_cycles += 1
            else:
                # Has 'in' but no 'out'
                if any(d == "in" for _, d in evs):
                    n_still_holding += 1

        # Token age at first KOL buy (relative to launch)
        ages = []
        for tok, evs in kol_data.items():
            first_in = next((b for b, d in evs if d == "in"), None)
            if first_in and tok in launch:
                age = first_in - launch[tok]
                if 0 <= age < 7200 * 7:  # only count reasonable ages (≤ 7 days)
                    ages.append(age)

        profile[kol] = {
            "n_tokens": n_tokens,
            "n_events": n_events,
            "n_buys":   n_buys,
            "n_sells":  n_sells,
            "buy_sell_ratio": n_buys / max(1, n_sells),
            "holds":    holds,  # list of block-counts
            "n_complete_cycles": n_complete_cycles,
            "n_still_holding": n_still_holding,
            "ages":     ages,    # blocks-since-launch when KOL first bought
        }
    return profile


def quantile(xs, q):
    if not xs: return None
    s = sorted(xs)
    i = int(q * (len(s) - 1))
    return s[i]


def co_trade_sequence(by_kol, multi_kol_tokens, meta):
    """For each token with ≥2 KOLs, who enters first? Compute order rank."""
    rank = defaultdict(lambda: defaultdict(int))  # kol → rank-position → count
    deltas = defaultdict(list)  # (first_kol, second_kol) → [block_delta]
    for tok in multi_kol_tokens:
        kol_first_in = {}
        for kol in PRIORITY:
            if kol in by_kol and tok in by_kol[kol]:
                evs = by_kol[kol][tok]
                first_in = next((b for b, d in evs if d == "in"), None)
                if first_in is not None:
                    kol_first_in[kol] = first_in
        if len(kol_first_in) < 2: continue
        # Sort by entry time
        order = sorted(kol_first_in.items(), key=lambda x: x[1])
        for i, (kol, _) in enumerate(order):
            rank[kol][i+1] += 1
        # Pairwise deltas (1st→2nd, 2nd→3rd, ...)
        for i in range(len(order)-1):
            k1, b1 = order[i]
            k2, b2 = order[i+1]
            deltas[(k1, k2)].append(b2 - b1)
    return rank, deltas


def theme_keywords(names):
    """Extract simple theme keywords from token names."""
    words = []
    for n in names:
        if not n: continue
        for w in re.findall(r"[A-Za-z]+", n.lower()):
            if 3 <= len(w) <= 14:
                words.append(w)
    return Counter(words).most_common(25)


def main():
    by_kol = load_events()
    meta = load_token_meta()
    launch = load_launch()

    # Multi-KOL tokens (≥2 priority KOLs touched)
    multi = {tok for tok, m in meta.items() if m["kol_count"] >= 2}

    print(f"\n=== Per-KOL profile ===\n")
    profile = per_kol_profile(by_kol, meta, launch)
    for kol, p in profile.items():
        print(f"--- KOL {kol} ---")
        print(f"  Distinct tokens (30d):   {p['n_tokens']}")
        print(f"  Total events:            {p['n_events']}")
        print(f"  Buys:                    {p['n_buys']}")
        print(f"  Sells:                   {p['n_sells']}")
        print(f"  Buy/sell ratio:          {p['buy_sell_ratio']:.2f}")
        print(f"  Tokens with completed in→out: {p['n_complete_cycles']}")
        print(f"  Tokens still holding (no exit): {p['n_still_holding']}")
        if p["holds"]:
            holds_min = [h * 12 / 60 for h in p["holds"]]
            print(f"  Hold time (minutes): p25={quantile(holds_min, 0.25):.1f}  "
                  f"p50={quantile(holds_min, 0.50):.1f}  p75={quantile(holds_min, 0.75):.1f}  "
                  f"p90={quantile(holds_min, 0.90):.1f}  max={max(holds_min):.0f}")
        if p["ages"]:
            ages_min = [a * 12 / 60 for a in p["ages"]]
            print(f"  Token age at entry (min): p25={quantile(ages_min, 0.25):.1f}  "
                  f"p50={quantile(ages_min, 0.50):.1f}  p75={quantile(ages_min, 0.75):.1f}  "
                  f"p90={quantile(ages_min, 0.90):.1f}")
        print()

    # Co-trade sequence
    print(f"=== Co-trade sequence (who enters first?) ===\n")
    rank, deltas = co_trade_sequence(by_kol, multi, meta)
    print(f"{'KOL':<5} {'1st':>5} {'2nd':>5} {'3rd':>5}")
    for kol in PRIORITY:
        r = rank[kol]
        print(f"{kol:<5} {r.get(1, 0):>5} {r.get(2, 0):>5} {r.get(3, 0):>5}")

    print(f"\n=== Avg block-gap between consecutive KOL entries ===")
    for (k1, k2), ds in sorted(deltas.items(), key=lambda x: -len(x[1])):
        if len(ds) < 3: continue
        avg = sum(ds) / len(ds)
        print(f"  {k1}→{k2}: n={len(ds)}, median_blocks={quantile(ds, 0.5):.0f}, "
              f"median_secs={quantile(ds, 0.5)*12:.0f}, avg_secs={avg*12:.0f}")

    # Theme analysis
    print(f"\n=== Token name themes per KOL ===")
    for kol in PRIORITY:
        tokens_set = set(by_kol[kol].keys())
        names = [meta[t]["name"] for t in tokens_set if t in meta]
        kw = theme_keywords(names)
        print(f"  {kol} top keywords: {[k for k,_ in kw[:15]]}")

    # Big-picture: how many tokens does each KOL share with others?
    print(f"\n=== Token overlap matrix (% shared) ===")
    sets = {k: set(by_kol[k].keys()) for k in PRIORITY if k in by_kol}
    print(f"     ", "  ".join(f"{k:>6}" for k in PRIORITY))
    for k1 in PRIORITY:
        if k1 not in sets: continue
        row = [k1]
        for k2 in PRIORITY:
            if k2 not in sets:
                row.append("    -")
                continue
            inter = len(sets[k1] & sets[k2])
            pct = 100 * inter / max(1, len(sets[k1]))
            row.append(f"{pct:>5.1f}%")
        print(f"  {row[0]:>3} ", "  ".join(row[1:]))

    # Reentry behavior
    print(f"\n=== Re-entry pattern (avg in-events per token) ===")
    for kol in PRIORITY:
        if kol not in by_kol: continue
        ins_per_tok = [sum(1 for _, d in evs if d == "in") for evs in by_kol[kol].values()]
        outs_per_tok = [sum(1 for _, d in evs if d == "out") for evs in by_kol[kol].values()]
        print(f"  {kol}: avg buys/token={sum(ins_per_tok)/max(1,len(ins_per_tok)):.2f}  "
              f"avg sells/token={sum(outs_per_tok)/max(1,len(outs_per_tok)):.2f}  "
              f"max_buys_in_one={max(ins_per_tok) if ins_per_tok else 0}")

    # Save full timeline JSONL
    timeline_path = ROOT / "data" / "kol_trade_timeline.jsonl"
    with open(timeline_path, "w") as f:
        for kol in PRIORITY:
            for tok, evs in by_kol.get(kol, {}).items():
                m = meta.get(tok, {})
                for blk, d in evs:
                    f.write(json.dumps({
                        "kol": kol, "token": tok, "block": blk, "dir": d,
                        "symbol": m.get("symbol", ""), "name": m.get("name", ""),
                        "kols_total": m.get("kol_count"),
                        "launch_block": launch.get(tok),
                        "blocks_since_launch": (blk - launch[tok]) if tok in launch else None,
                    }) + "\n")
    print(f"\nWrote timeline: {timeline_path}")


if __name__ == "__main__":
    main()
