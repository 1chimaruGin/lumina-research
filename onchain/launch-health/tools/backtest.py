"""
launch-health/backtest.py — validate launch-health scoring on historical tokens.

For each fourmeme token in lumina.token_buyers:
  1. Replay events through TokenState up to a chosen "decide block" (e.g. 10)
  2. Compute HealthScore at that point
  3. Compare across outcome buckets (RUG/WIN/MIGRATED)

If launch-health combined with dev × theme gives meaningfully higher AUC than
dev × theme alone, the launch-health filter is worth shipping.

Output: research/2026-05-01_launch_health_backtest.{csv,md}
"""
import csv, json, sys, time
from collections import defaultdict
from pathlib import Path
sys.path.insert(0, "/home/kyi/LuminaV2/onchain/launchpad-snipe/tools")
sys.path.insert(0, str(Path(__file__).resolve().parent))
from db import get_client
from launch_health import TokenState, update_state, score


ROOT = Path("/home/kyi/LuminaV2/onchain/research")
DECIDE_BLOCK = 10  # observe first 10 blocks then decide


def auc(pos_scores, neg_scores):
    if not pos_scores or not neg_scores: return 0.5
    all_s = [(s, 1) for s in pos_scores] + [(s, 0) for s in neg_scores]
    all_s.sort()
    rs_pos = 0.0
    n = len(all_s); i = 0
    while i < n:
        j = i
        while j < n and all_s[j][0] == all_s[i][0]: j += 1
        avg_rank = (i + j + 1) / 2
        for k in range(i, j):
            if all_s[k][1] == 1: rs_pos += avg_rank
        i = j
    nP, nN = len(pos_scores), len(neg_scores)
    return (rs_pos - nP * (nP + 1) / 2) / (nP * nN)


def main():
    c = get_client()
    c.command("SET max_memory_usage=15000000000")

    # Limit sample for tractability — focus on tokens from active devs (dev_score > 0)
    # to make the test relevant to the trading scenario.
    print("Loading dev scores from CSV…")
    dev_scores = {}
    for r in csv.DictReader(open(ROOT / "2026-05-01_dev_scores.csv")):
        dev_scores[r["dev_wallet"].lower()] = float(r["composite_score"])
    # Use top 1,000 devs by composite (CH IN-clause max_query_size limit).
    # This still gives us tens of thousands of historical tokens to backtest on.
    top_devs = sorted(dev_scores.items(), key=lambda x: -x[1])[:1000]
    target_devs = {d for d, s in top_devs}
    print(f"  {len(target_devs):,} top devs (min score in set: {top_devs[-1][1]:.4f})")

    # Pull all events for these devs' tokens, capped to first DECIDE_BLOCK + 200 blocks
    # (need extra for outcome computation).
    print(f"Pulling events (first {DECIDE_BLOCK + 134} blocks per token)…")
    devs_csv = "','".join(target_devs)
    rows = c.query(f"""
      SELECT b.token_addr, ts.dev_wallet, ts.first_block, ts.migrated,
             b.block, b.log_index, b.is_buy, b.buyer, b.quote_in, b.tokens_out
      FROM lumina.token_buyers b
      INNER JOIN lumina.token_summary ts ON b.token_addr = ts.token_addr
      WHERE ts.launchpad = 'fourmeme'
        AND ts.dev_wallet IN ('{devs_csv}')
        AND b.block - ts.first_block BETWEEN 0 AND {DECIDE_BLOCK + 134}
        AND b.tokens_out > 0
      ORDER BY b.token_addr, b.block, b.log_index
    """).result_rows
    print(f"  {len(rows):,} events")

    # Group events by token
    token_events = defaultdict(list)
    token_meta = {}
    for r in rows:
        tok = r[0]
        token_meta[tok] = {
            "dev_wallet": (r[1] or "").lower(),
            "first_block": int(r[2]),
            "migrated": int(r[3] or 0),
        }
        token_events[tok].append({
            "block": int(r[4]),
            "log_index": int(r[5]),
            "is_buy": bool(r[6]),
            "actor": (r[7] or "").lower(),
            "quote_in": int(r[8] or 0),
            "tokens_out": int(r[9] or 0),
        })
    print(f"  {len(token_events):,} unique tokens")

    # For each token, replay events to DECIDE_BLOCK, then compute peak after that
    print("Replaying events + computing health…")
    results = []
    t0 = time.time()
    for i, (tok, evs) in enumerate(token_events.items()):
        meta = token_meta[tok]
        state = TokenState(
            token_addr=tok,
            dev_wallet=meta["dev_wallet"],
            create_block=meta["first_block"],
        )
        # Replay events with offset ≤ DECIDE_BLOCK
        peak_post = 0.0
        entry_mcap = 0.0
        for e in evs:
            offset = e["block"] - meta["first_block"]
            if offset <= DECIDE_BLOCK:
                update_state(
                    state,
                    block=e["block"], log_index=e["log_index"],
                    is_buy=e["is_buy"], actor=e["actor"],
                    quote_in=e["quote_in"], tokens_out=e["tokens_out"],
                )
                # Track first non-dev buy mcap as entry
                if e["is_buy"] and e["actor"] != meta["dev_wallet"] and entry_mcap == 0:
                    if e["tokens_out"] > 0:
                        m = (e["quote_in"] / e["tokens_out"]) * 1e9 * 640
                        if 500 <= m <= 50_000:
                            entry_mcap = m
            else:
                # Compute peak from post-decide events
                if e["tokens_out"] > 0:
                    m = (e["quote_in"] / e["tokens_out"]) * 1e9 * 640
                    if 500 <= m <= 100_000 and m > peak_post:
                        peak_post = m
        if entry_mcap == 0 or peak_post == 0:
            continue
        peak_x = peak_post / entry_mcap
        health = score(state)
        results.append({
            "token": tok,
            "dev_score": dev_scores.get(meta["dev_wallet"], 0.0),
            "entry_mcap": entry_mcap,
            "peak_x": peak_x,
            "migrated": meta["migrated"],
            "health_combined": health.combined,
            "holders_score": health.holders_score,
            "distribution_score": health.distribution_score,
            "bundle_score": health.bundle_score,
            "velocity_score": health.velocity_score,
            "dev_sell_score": health.dev_sell_score,
            "n_holders_b3": health.n_holders_b3,
            "n_holders_b10": health.n_holders_b10,
            "top1_pct": health.top1_pct,
            "bundle_buyers_b1": health.bundle_buyers_b1,
            "dev_sold": health.dev_sold,
        })
        if (i+1) % 10000 == 0:
            el = time.time() - t0
            rate = (i+1) / el
            print(f"  {i+1:,}/{len(token_events):,}  rate={rate:.0f}/s  "
                  f"eta={int((len(token_events)-i-1)/max(1,rate))}s", flush=True)
    print(f"  scored {len(results):,} tokens")

    # === Analysis ===
    # AUC for health alone, dev×health, etc.
    pos_5x = [r for r in results if r["peak_x"] >= 5]
    neg_rug = [r for r in results if r["peak_x"] < 1.3]
    print(f"\n=== AUC comparisons (≥5× pump vs RUG_FLAT) ===")
    print(f"n_pos={len(pos_5x):,}  n_neg={len(neg_rug):,}")
    a_dev = auc([r["dev_score"] for r in pos_5x], [r["dev_score"] for r in neg_rug][:50000])
    a_health = auc([r["health_combined"] for r in pos_5x], [r["health_combined"] for r in neg_rug][:50000])
    a_combo = auc([r["dev_score"] * r["health_combined"] for r in pos_5x],
                  [r["dev_score"] * r["health_combined"] for r in neg_rug][:50000])
    print(f"  AUC dev_score only:        {a_dev:.4f}")
    print(f"  AUC health_combined only:  {a_health:.4f}")
    print(f"  AUC dev × health combined: {a_combo:.4f}")

    # Component-wise AUC
    print(f"\n=== Component-wise AUC (each scoring dim alone) ===")
    for comp in ["holders_score","distribution_score","bundle_score","velocity_score","dev_sell_score"]:
        a = auc([r[comp] for r in pos_5x], [r[comp] for r in neg_rug][:50000])
        print(f"  {comp:<25} {a:.4f}")

    # Top-1% / 5% / 10% by combined score
    print(f"\n=== Lift curve (sorted by dev × health) ===")
    rs = sorted(results, key=lambda r: -(r["dev_score"] * r["health_combined"]))
    for d in [1, 5, 10, 25, 50]:
        n = max(1, int(len(rs) * d / 100))
        slc = rs[:n]
        mig = sum(1 for x in slc if x["migrated"])
        n5 = sum(1 for x in slc if x["peak_x"] >= 5)
        n2 = sum(1 for x in slc if x["peak_x"] >= 2)
        print(f"  top {d:>2}%: n={n:>6,}  mig={100*mig/n:>5.2f}%  "
              f"≥2×={100*n2/n:>5.2f}%  ≥5×={100*n5/n:>5.2f}%")

    # Save full per-token CSV
    out_csv = ROOT / "2026-05-01_launch_health_backtest.csv"
    with open(out_csv, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(results[0].keys()))
        w.writeheader()
        w.writerows(results)
    print(f"\nSaved {out_csv}  ({len(results):,} rows)")


if __name__ == "__main__":
    main()
