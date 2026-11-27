#!/usr/bin/env python3
"""
launchpad_scorer_backtest.py — score-based launchpad sniper with adaptive exit.

Scoring (per user spec):
  A. Known profitable snipers in block 1   HIGH (3 pts) — clean-KOLs ∩ block≤1 buyers
  B. No single wallet >30% of buys         MED  (2 pts) — max_buyer_qi/total ≤ 0.30 in block 1-2
  C. Buy velocity accelerating block 1→2   HIGH (3 pts) — events_b2 / events_b1 ≥ 1.5
  D. Fill rate projects graduation <1hr    MED  (2 pts) — extrapolated rate hits 24 BNB <60min
  E. Zero sells in block 2                 MED  (2 pts) — n_sells_b2 == 0
  F. Dev is magnet (≥2 KOL-attract tokens) HIGH (3 pts) — dev ∈ magnet_devs

Universe: tokens from magnet-devs (devs with ≥2 historical KOL-attract tokens).
Entry: first event at block ≥ 3 (after scoring window).
Exit: D-kelly adaptive (arm=+20%, trail=10%, hard_SL=-30%, max_hold=200 blocks).
Costs: 0.03 BNB position, 1% fee/side + size-aware slip + 1 gwei gas.

Output: per-token CSV with score + outcome, plus win%/$ buckets by score.
"""
import json, csv, sys, time
from pathlib import Path
from collections import defaultdict
from statistics import mean

sys.path.insert(0, "/home/kyi/LuminaV2/onchain/launchpad-snipe/tools")
from db import get_client

BNB_USD = 640.0
SIZE_BNB = 0.03
FEE_PER_SIDE = 0.01
GAS_BNB = 0.00056
TOTAL_SUPPLY = 1_000_000_000

# Exit policy (D-kelly): arm trailing at +20%, trail 10% from peak, hard SL -30%
ARM_PCT      = 0.20
TRAIL_PCT    = 0.10
HARD_SL_PCT  = 0.30
MAX_HOLD_BLK = 200
ENTRY_BLOCK_OFFSET = 3   # enter on first event at block >= create+3 (scoring window done)

# Scoring weights
W_HIGH = 3
W_MED  = 2

# Fill-rate threshold: graduation at 24 BNB. If first-2-blocks rate × 1hr >= 24 BNB, signal D fires.
# 2 blocks ≈ 0.9 sec. So min BNB/2blk for "<1hr graduation" = 24 / (3600/0.9) = 0.006 BNB.
# Use tighter threshold = 0.3 BNB in first 2 blocks (real "fast fill")
FILL_RATE_MIN_BNB_2BLK = 0.3

OUT_CSV = Path("/home/kyi/LuminaV2/onchain/research/2026-05-14_launchpad_scorer.csv")
OUT_MD  = Path("/home/kyi/LuminaV2/onchain/research/2026-05-14_launchpad_scorer.md")


def mcap(qi, to):
    if not to or to == 0: return 0
    return (float(qi) / float(to)) * TOTAL_SUPPLY * BNB_USD


def slip(s, m):
    if m <= 0: return 0.5
    return min(0.5, s / (m / BNB_USD))


def pnl_copy(em, ex):
    if em <= 0 or ex <= 0: return 0.0
    si, so = slip(SIZE_BNB, em), slip(SIZE_BNB, ex)
    g = ex / em
    net = g * (1 - FEE_PER_SIDE - si) * (1 - FEE_PER_SIDE - so)
    return (SIZE_BNB * net - SIZE_BNB - GAS_BNB) * BNB_USD


def simulate_adaptive(events, em):
    """D-kelly: arm trail after +20%, exit at peak*(1-trail), hard SL at -30%."""
    sl_thresh = em * (1 - HARD_SL_PCT)
    arm_thresh = em * (1 + ARM_PCT)
    armed = False
    peak = em
    last = em
    for e in events:
        m = mcap(e["quote_in"], e["tokens_out"])
        if m <= 0: continue
        if m > em * 50 and e["quote_in"] < 1e15: continue
        last = m
        if m > peak: peak = m
        if not armed and peak >= arm_thresh:
            armed = True
        if m <= sl_thresh:
            return pnl_copy(em, m), "sl"
        if armed and m <= peak * (1 - TRAIL_PCT):
            return pnl_copy(em, m), "trail"
    return pnl_copy(em, last), "end"


def main():
    c = get_client()
    c.command("SET max_memory_usage=10000000000")

    # Step 1: build magnet_devs set
    print("[1/4] Building magnet-dev set (≥2 historical KOL-attract tokens)…")
    t0 = time.time()
    c.command("DROP TABLE IF EXISTS _magnet_devs")
    c.command("""
        CREATE TABLE _magnet_devs ENGINE=MergeTree ORDER BY dev_wallet AS
        SELECT t.dev_wallet
        FROM tokens t
        INNER JOIN features_mig f ON f.token_addr = t.token_addr
        WHERE f.has_kol_b3 = 1
        GROUP BY t.dev_wallet
        HAVING count() >= 2
    """)
    n_devs = c.query("SELECT count() FROM _magnet_devs").result_rows[0][0]
    print(f"  {n_devs:,} magnet-devs ({time.time()-t0:.1f}s)")

    # Step 2: candidate tokens (from magnet-devs, with enough activity for scoring)
    print("[2/4] Loading candidate tokens (magnet-dev × buyers_b3 >= 2)…")
    t1 = time.time()
    rows = c.query("""
        SELECT t.token_addr, t.dev_wallet, t.create_block, t.create_ts
        FROM tokens t
        INNER JOIN features_mig f ON f.token_addr = t.token_addr
        WHERE t.dev_wallet IN (SELECT dev_wallet FROM _magnet_devs)
          AND f.buyers_b3 >= 2
        ORDER BY t.create_block DESC
        LIMIT 20000
    """).result_rows
    print(f"  {len(rows):,} candidate tokens ({time.time()-t1:.1f}s)")

    tokens = [{"addr": r[0], "dev": r[1], "create_block": r[2], "create_ts": r[3]}
              for r in rows]

    # Step 3: pull first-events for each token (block 0..5 = scoring window 0-2 + entry at 3)
    print("[3/4] Pulling early events + simulating adaptive exit…")
    BATCH = 1500
    records = []
    skipped = defaultdict(int)
    t2 = time.time()
    # Need clean KOL set in-memory for sniper detection
    kol_rows = c.query("SELECT wallet FROM _kol_clean").result_rows
    kol_set = {r[0].lower() for r in kol_rows}

    for i in range(0, len(tokens), BATCH):
        batch = tokens[i:i+BATCH]
        toks = "','".join(t["addr"] for t in batch)
        # Pull events in first ~250 blocks (covers scoring + adaptive exit window)
        ev_rows = c.query(f"""
            SELECT b.token_addr, b.block, b.log_index, b.is_buy, b.buyer,
                   toFloat64(b.quote_in)/1e18 AS qi_bnb,
                   toFloat64(b.quote_in) AS qi_wei,
                   toFloat64(b.tokens_out) AS to_amt,
                   t.create_block
            FROM token_buyers b
            INNER JOIN tokens t ON t.token_addr = b.token_addr
            WHERE b.token_addr IN ('{toks}')
              AND b.block - t.create_block BETWEEN 0 AND 220
            ORDER BY b.token_addr, b.block, b.log_index
        """).result_rows

        per_tok = defaultdict(list)
        for er in ev_rows:
            per_tok[er[0]].append(er)

        for tok_info in batch:
            tok = tok_info["addr"]
            evs = per_tok.get(tok, [])
            if len(evs) < 3:
                skipped["too_few_events"] += 1
                continue
            cb = tok_info["create_block"]

            # === Scoring window: blocks 0-2 (relative to create_block) ===
            score_window = [e for e in evs if e[1] - cb <= 2]
            b1_events = [e for e in score_window if e[1] - cb <= 1]
            b2_events = [e for e in score_window if e[1] - cb == 2]
            # In some cases create_block == first block, but the dev's own buy is at block 0.
            # All buyer events with block - cb in [0, 2] count.

            # SIGNAL A: known snipers (clean KOLs) in blocks 0-1
            kols_in_b1 = {e[4].lower() for e in b1_events
                          if e[3] == 1 and e[4].lower() in kol_set}
            sig_A = len(kols_in_b1) >= 1

            # SIGNAL B: no single buyer >30% of total buy BNB in block 0-2
            buys_in_window = [(e[4].lower(), e[5]) for e in score_window if e[3] == 1]
            if buys_in_window:
                total_bnb_2blk = sum(qi for _, qi in buys_in_window)
                by_buyer = defaultdict(float)
                for buyer, qi in buys_in_window:
                    by_buyer[buyer] += qi
                max_share = max(by_buyer.values()) / total_bnb_2blk if total_bnb_2blk > 0 else 1.0
                sig_B = max_share <= 0.30
            else:
                total_bnb_2blk = 0
                sig_B = False

            # SIGNAL C: buy velocity block1→2 ≥ 1.5×
            n_buys_b1 = sum(1 for e in b1_events if e[3] == 1)
            n_buys_b2 = sum(1 for e in b2_events if e[3] == 1)
            sig_C = (n_buys_b2 >= 1.5 * n_buys_b1) and (n_buys_b1 >= 1)

            # SIGNAL D: fill rate projects graduation <1hr
            #   If total BNB in 2 blocks (~0.9s) extrapolates to ≥24 BNB in <1hr,
            #   that's a fast-fill signal. Use tighter empirical threshold.
            sig_D = total_bnb_2blk >= FILL_RATE_MIN_BNB_2BLK

            # SIGNAL E: zero sells in block 2
            n_sells_b2 = sum(1 for e in b2_events if e[3] == 0)
            sig_E = n_sells_b2 == 0

            # SIGNAL F: dev is magnet — pre-filtered universe, so always 1
            sig_F = True

            score = (W_HIGH * (sig_A + sig_C + sig_F) +
                     W_MED  * (sig_B + sig_D + sig_E))

            # === Entry: first event at block >= cb + ENTRY_BLOCK_OFFSET ===
            entry_ev = next((e for e in evs if e[1] - cb >= ENTRY_BLOCK_OFFSET), None)
            if not entry_ev:
                skipped["no_entry_event"] += 1
                continue
            entry_mcap = mcap(entry_ev[6], entry_ev[7])
            if entry_mcap <= 0:
                skipped["bad_entry_mcap"] += 1
                continue
            entry_block_actual = entry_ev[1]
            # Events after entry, within max_hold window
            post_entry = [{"quote_in": e[6], "tokens_out": e[7]}
                          for e in evs
                          if e[1] > entry_block_actual
                          and e[1] - entry_block_actual <= MAX_HOLD_BLK]

            pnl, reason = simulate_adaptive(post_entry, entry_mcap)

            records.append({
                "token": tok, "dev": tok_info["dev"], "create_block": cb,
                "sig_A": int(sig_A), "sig_B": int(sig_B), "sig_C": int(sig_C),
                "sig_D": int(sig_D), "sig_E": int(sig_E), "sig_F": int(sig_F),
                "score": score, "entry_mcap": round(entry_mcap, 2),
                "n_buys_b1": n_buys_b1, "n_buys_b2": n_buys_b2,
                "bnb_2blk": round(total_bnb_2blk, 4),
                "kols_in_b1": len(kols_in_b1), "n_sells_b2": n_sells_b2,
                "exit_reason": reason, "pnl_usd": round(pnl, 2),
            })
        elapsed = time.time() - t2
        if (i // BATCH) % 3 == 0:
            print(f"  batch {i//BATCH + 1}/{(len(tokens)-1)//BATCH + 1}  "
                  f"recs={len(records):,}  elapsed={elapsed:.0f}s", flush=True)

    print(f"\nSimulated {len(records):,} trades ({sum(skipped.values()):,} skipped)")
    print(f"  skip reasons: {dict(skipped)}")

    # Step 4: bucket by score
    print("\n[4/4] Aggregating by score bucket…")
    by_score = defaultdict(lambda: {"n": 0, "pnl": 0.0, "wins": 0,
                                     "tp": 0, "sl": 0, "end": 0})
    for r in records:
        s = by_score[r["score"]]
        s["n"] += 1; s["pnl"] += r["pnl_usd"]
        if r["pnl_usd"] > 0: s["wins"] += 1
        if r["exit_reason"] == "trail": s["tp"] += 1
        elif r["exit_reason"] == "sl": s["sl"] += 1
        else: s["end"] += 1

    # Cumulative ≥ threshold
    sorted_scores = sorted(by_score.keys())
    cum = []
    total_n = sum(by_score[s]["n"] for s in sorted_scores)
    total_pnl = sum(by_score[s]["pnl"] for s in sorted_scores)

    # CSV
    records.sort(key=lambda r: -r["score"])
    fields = ["row","score","token","dev","create_block","sig_A","sig_B","sig_C","sig_D",
              "sig_E","sig_F","entry_mcap","n_buys_b1","n_buys_b2","bnb_2blk",
              "kols_in_b1","n_sells_b2","exit_reason","pnl_usd"]
    with open(OUT_CSV, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for i, r in enumerate(records, 1):
            r["row"] = i
            w.writerow(r)

    # Markdown
    md = ["# Launchpad scorer backtest — D-kelly adaptive exit (2026-05-14)\n"]
    md.append(f"Universe: magnet-devs (n={n_devs:,}) × buyers_b3 ≥ 2; "
              f"latest {len(tokens):,} tokens scored, {len(records):,} simulated.\n")
    md.append(f"Score components (max 15):")
    md.append(f"- A. Clean KOL in block 0-1            (HIGH 3)")
    md.append(f"- B. Max buyer share ≤ 30%             (MED  2)")
    md.append(f"- C. Buy velocity b1→b2 ≥ 1.5×         (HIGH 3)")
    md.append(f"- D. ≥{FILL_RATE_MIN_BNB_2BLK} BNB in first 2 blocks      (MED  2)")
    md.append(f"- E. Zero sells in block 2             (MED  2)")
    md.append(f"- F. Dev is magnet (pre-filter)         (HIGH 3) [always 1]\n")
    md.append(f"Exit: adaptive (arm=+20% trail=10% SL=−30% max=200 blocks)\n")

    md.append("## Per-score-bucket results\n")
    md.append("| Score | Trades | Win % | $/trade | Total | trail | SL | end |")
    md.append("|---|---|---|---|---|---|---|---|")
    for s in sorted_scores:
        b = by_score[s]
        if b["n"] == 0: continue
        md.append(f"| **{s}** | {b['n']:,} | {100*b['wins']/b['n']:.1f}% | "
                  f"${b['pnl']/b['n']:+.2f} | ${b['pnl']:+,.0f} | "
                  f"{b['tp']} | {b['sl']} | {b['end']} |")
    md.append("")

    md.append("## Cumulative threshold (score ≥ X)\n")
    md.append("| Score ≥ | Trades | Win % | $/trade | Total |")
    md.append("|---|---|---|---|---|")
    for thresh in sorted_scores:
        agg = {"n": 0, "pnl": 0.0, "wins": 0}
        for s in sorted_scores:
            if s >= thresh:
                agg["n"] += by_score[s]["n"]
                agg["pnl"] += by_score[s]["pnl"]
                agg["wins"] += by_score[s]["wins"]
        if agg["n"] == 0: continue
        md.append(f"| **≥ {thresh}** | {agg['n']:,} | {100*agg['wins']/agg['n']:.1f}% | "
                  f"${agg['pnl']/agg['n']:+.2f} | ${agg['pnl']:+,.0f} |")
    OUT_MD.write_text("\n".join(md))

    print(f"\nCSV: {OUT_CSV}")
    print(f"MD:  {OUT_MD}")
    print(f"Total simulated: {len(records):,}  total PnL: ${total_pnl:+,.0f}")
    print(f"Overall win %: {100*sum(1 for r in records if r['pnl_usd']>0)/max(1,len(records)):.1f}%")
    print(f"Overall $/trade: ${total_pnl/max(1,len(records)):+.2f}")
    print("\n=== Score ladder ===")
    for s in sorted_scores:
        b = by_score[s]
        if b["n"] == 0: continue
        print(f"  score={s:>2}: n={b['n']:>5}  win={100*b['wins']/b['n']:5.1f}%  "
              f"$/trade=${b['pnl']/b['n']:+.2f}  total=${b['pnl']:+,.0f}")


if __name__ == "__main__":
    main()
