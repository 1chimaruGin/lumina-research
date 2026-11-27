#!/usr/bin/env python3
"""
track6_sniper_consensus.py — SNIPER_CONSENSUS technique backtest.

Thesis: instead of copying one named KOL, enter when N independent
profitable wallets (Track 2 _smart_snipers) converge on the SAME fresh
token within the first 10 blocks. Convergence of independent smart money
is a higher-conviction, D-independent signal.

Entry trigger: the block at which the Nth distinct smart-sniper BUY lands
               (within first CONV_WINDOW blocks of token creation).
Entry price:   first event AFTER that trigger block (+1 block, realistic).
Exit:          adaptive trail (arm/trail/hard_SL) — grid a few configs.
Costs:         0.03 BNB, 1% fee/side + size-aware slip + 1 gwei gas.

Grid:
  N (consensus threshold) ∈ {2, 3, 4}
  CONV_WINDOW (blocks)    ∈ {10}
  exit configs            ∈ {(0.20,0.10),(0.40,0.15),(0.50,0.20)} arm/trail, SL=-30

Output: per-(N, exit) summary + per-token CSV for best cell.
"""
import json, csv, sys, time
from pathlib import Path
from collections import defaultdict

sys.path.insert(0, "/home/kyi/LuminaV2/onchain/launchpad-snipe/tools")
from db import get_client

BNB_USD = 640.0
SIZE_BNB = 0.03
FEE_PER_SIDE = 0.01
GAS_BNB = 0.00056
TOTAL_SUPPLY = 1_000_000_000
HARD_SL_PCT = 0.30
MAX_HOLD_BLK = 200
CONV_WINDOW = 10

N_GRID = [2, 3, 4]
EXIT_GRID = [(0.20, 0.10), (0.40, 0.15), (0.50, 0.20)]  # (arm, trail)

OUT_MD  = Path("/home/kyi/LuminaV2/onchain/research/2026-05-15_sniper_consensus.md")
OUT_CSV = Path("/home/kyi/LuminaV2/onchain/research/2026-05-15_sniper_consensus.csv")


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


def sim_adaptive(events, em, arm, trail):
    sl_thresh = em * (1 - HARD_SL_PCT)
    arm_thresh = em * (1 + arm)
    armed = False
    peak = em
    last = em
    for qi, to in events:
        m = mcap(qi, to)
        if m <= 0: continue
        if m > em * 50 and qi < 1e15: continue
        last = m
        if m > peak: peak = m
        if not armed and peak >= arm_thresh:
            armed = True
        if m <= sl_thresh:
            return pnl_copy(em, m), "sl"
        if armed and m <= peak * (1 - trail):
            return pnl_copy(em, m), "trail"
    return pnl_copy(em, last), "end"


def main():
    c = get_client()
    c.command("SET max_memory_usage=18000000000")

    # 1. Find tokens with >=2 smart snipers in first CONV_WINDOW blocks,
    #    and the block at which the Nth distinct sniper bought.
    print("[1/3] Finding consensus tokens + Nth-sniper trigger blocks…")
    t0 = time.time()
    rows = c.query(f"""
        WITH ss_buys AS (
            SELECT
                t.token_addr,
                b.buyer,
                min(b.block) AS first_buy_block,
                t.create_block
            FROM tokens t
            INNER JOIN token_buyers b ON b.token_addr = t.token_addr
            WHERE b.is_buy = 1
              AND b.block - t.create_block <= {CONV_WINDOW}
              AND b.buyer IN (SELECT wallet FROM _smart_snipers)
            GROUP BY t.token_addr, b.buyer, t.create_block
        )
        SELECT
            token_addr,
            create_block,
            groupArray(first_buy_block) AS sniper_blocks
        FROM ss_buys
        GROUP BY token_addr, create_block
        HAVING length(sniper_blocks) >= 2
    """).result_rows
    print(f"  {len(rows):,} tokens with ≥2 converging smart snipers "
          f"({time.time()-t0:.0f}s)")

    # For each, sort sniper blocks → the Nth one is the trigger
    tokens = []
    for tok, cb, sniper_blocks in rows:
        sb = sorted(sniper_blocks)
        tokens.append({"addr": tok, "cb": cb, "sniper_blocks": sb,
                        "n_snipers": len(sb)})

    # 2. Pull event windows (block 0..220) for these tokens
    print("[2/3] Pulling event windows…")
    t1 = time.time()
    BATCH = 1500
    events_by_tok = {}
    addrs = [t["addr"] for t in tokens]
    for i in range(0, len(addrs), BATCH):
        batch = addrs[i:i+BATCH]
        toks = "','".join(batch)
        ev = c.query(f"""
            SELECT b.token_addr, b.block,
                   toFloat64(b.quote_in) AS qi, toFloat64(b.tokens_out) AS to_amt
            FROM token_buyers b
            INNER JOIN tokens t ON t.token_addr = b.token_addr
            WHERE b.token_addr IN ('{toks}')
              AND b.block - t.create_block BETWEEN 0 AND 220
            ORDER BY b.token_addr, b.block, b.log_index
        """).result_rows
        cur = defaultdict(list)
        for r in ev:
            cur[r[0]].append((r[1], r[2], r[3]))
        events_by_tok.update(cur)
        if (i // BATCH) % 4 == 0:
            print(f"  batch {i//BATCH+1}/{(len(addrs)-1)//BATCH+1} "
                  f"({time.time()-t1:.0f}s)", flush=True)
    print(f"  events loaded ({time.time()-t1:.0f}s)")

    # 3. Grid: for each N threshold and exit config
    print("[3/3] Simulating grid…")
    results = {}   # (N, arm, trail) -> stats
    best_cell = None
    best_records = None

    for N in N_GRID:
        for (arm, trail) in EXIT_GRID:
            recs = []
            for ti in tokens:
                sb = ti["sniper_blocks"]
                if len(sb) < N:
                    continue
                trigger_block = sb[N-1]      # Nth distinct sniper's first buy
                evs = events_by_tok.get(ti["addr"], [])
                # entry = first event with block > trigger_block (+1 block)
                entry = next((e for e in evs if e[0] > trigger_block), None)
                if not entry:
                    continue
                eb = entry[0]
                em = mcap(entry[1], entry[2])
                if em <= 0:
                    continue
                post = [(q, to) for (blk, q, to) in evs
                        if blk > eb and blk - eb <= MAX_HOLD_BLK]
                pnl, reason = sim_adaptive(post, em, arm, trail)
                recs.append({"token": ti["addr"], "n_snipers": ti["n_snipers"],
                             "trigger_block": trigger_block, "entry_mcap": round(em,2),
                             "exit_reason": reason, "pnl_usd": round(pnl,2)})
            n = len(recs)
            if n == 0:
                continue
            total = sum(r["pnl_usd"] for r in recs)
            wins = sum(1 for r in recs if r["pnl_usd"] > 0)
            stat = {"N": N, "arm": arm, "trail": trail, "n": n,
                    "total": total, "per_trade": total/n,
                    "win_pct": 100*wins/n}
            results[(N, arm, trail)] = stat
            if best_cell is None or total > results[best_cell]["total"]:
                best_cell = (N, arm, trail)
                best_records = recs

    # Span estimate: tokens sorted by recency? Use block range of triggers.
    all_trigs = [ti["sniper_blocks"][1] for ti in tokens if len(ti["sniper_blocks"])>=2]
    span_days = max(1, int((max(all_trigs) - min(all_trigs)) * 0.45 / 86400)) if all_trigs else 1

    md = ["# Track 6: SNIPER_CONSENSUS backtest — 2026-05-15\n"]
    md.append("Enter when the Nth independent smart-sniper (Track 2 set) buys a")
    md.append(f"fresh token within {CONV_WINDOW} blocks of creation; entry +1 block")
    md.append(f"after that trigger; adaptive trail exit; SL=−{int(HARD_SL_PCT*100)}%.\n")
    md.append(f"Universe: {len(tokens):,} tokens with ≥2 converging snipers.")
    md.append(f"Block-span of sample ≈ {span_days} days.\n")
    md.append("## Grid (N threshold × exit config)\n")
    md.append("| N | arm | trail | Trades | Win % | $/trade | Total | $/day |")
    md.append("|---|---|---|---|---|---|---|---|")
    for (N, arm, trail), s in sorted(results.items(),
                                      key=lambda kv: -kv[1]["total"]):
        md.append(f"| {N} | +{int(arm*100)}% | {int(trail*100)}% | {s['n']:,} | "
                  f"{s['win_pct']:.1f}% | ${s['per_trade']:+.2f} | "
                  f"${s['total']:+,.0f} | ${s['total']/span_days:+.2f} |")
    md.append("")
    if best_cell:
        N, arm, trail = best_cell
        s = results[best_cell]
        md.append(f"## Best cell: N≥{N}, arm=+{int(arm*100)}%, trail={int(trail*100)}%\n")
        md.append(f"- {s['n']:,} trades, {s['win_pct']:.1f}% win, "
                  f"${s['per_trade']:+.2f}/trade")
        md.append(f"- Total ${s['total']:+,.0f} over ≈{span_days} days = "
                  f"**${s['total']/span_days:+.2f}/day at 0.03 BNB**")
        md.append(f"- Live realization 50-70% → "
                  f"${s['total']/span_days*0.5:+.0f} to "
                  f"${s['total']/span_days*0.7:+.0f}/day\n")

    md.append("## vs PORTFOLIO_KOPY\n")
    md.append("PORTFOLIO_KOPY (6-KOL copy): $52/day backtest, $57/day live pace, "
              "D-dependent (~66% from D).")
    md.append("SNIPER_CONSENSUS: D-independent (consensus of any profitable wallets).")

    OUT_MD.write_text("\n".join(md))

    if best_records:
        best_records.sort(key=lambda r: -r["pnl_usd"])
        with open(OUT_CSV, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(best_records[0].keys()))
            w.writeheader()
            w.writerows(best_records)

    print(f"\nMD:  {OUT_MD}")
    print(f"CSV: {OUT_CSV}")
    print(f"\nSpan ≈ {span_days} days, {len(tokens):,} consensus tokens")
    print("\n=== Grid (sorted by total) ===")
    for (N, arm, trail), s in sorted(results.items(),
                                      key=lambda kv: -kv[1]["total"]):
        print(f"  N≥{N} arm+{int(arm*100)}% trail{int(trail*100)}%: "
              f"n={s['n']:>4} win={s['win_pct']:>4.1f}% "
              f"$/trade=${s['per_trade']:+.2f} total=${s['total']:+,.0f} "
              f"$/day=${s['total']/span_days:+.2f}")


if __name__ == "__main__":
    main()
