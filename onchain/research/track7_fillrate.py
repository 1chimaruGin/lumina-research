#!/usr/bin/env python3
"""
track7_fillrate.py — FILL_RATE technique backtest (mechanical, no wallet copy).

Thesis: a four.meme token's BNB bonded in the first 3 blocks is a mechanical
graduation-trajectory signal, independent of which wallet is buying. Probe 3
showed 2-5 BNB/3blk → 13.6× migration lift, pump_b3 = 1.30.

Entry trigger: token has bonded >= FILL_MIN BNB by block 3.
Entry price:   first event at block >= create+4 (right after signal confirms).
Exit:          adaptive trail (arm/trail/hard_SL=-30%), grid a few.
Costs:         0.03 BNB, 1% fee/side + size-aware slip + 1 gwei gas.

Also tests stacking with dev's own first-buy >= 1 BNB (Probe 4 signal).

The honest question (post-CONSENSUS lesson): does entering at block 4 — AFTER
the +30% block-3 pump — still leave enough upside for the adaptive trail?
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
ENTRY_OFFSET = 4   # enter just after the block-3 fill signal

# Fill-rate buckets to test (BNB bonded in first 3 blocks)
FILL_BUCKETS = [(1.0, 2.0), (2.0, 5.0), (5.0, 1e9), (2.0, 1e9)]
EXIT_GRID = [(0.20, 0.10), (0.40, 0.15), (0.50, 0.20)]   # (arm, trail)

OUT_MD = Path("/home/kyi/LuminaV2/onchain/research/2026-05-15_fillrate.md")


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

    # 1. Per-token: bnb bonded by block 3, dev first-buy bnb, create_block
    print("[1/3] Computing fill-rate + dev-buy per token…")
    t0 = time.time()
    rows = c.query("""
        SELECT
            t.token_addr, t.create_block,
            sumIf(toFloat64(b.quote_in)/1e18, b.is_buy=1 AND b.block - t.create_block <= 3) AS bnb_b3,
            sumIf(toFloat64(b.quote_in)/1e18, b.is_buy=1 AND b.buyer=t.dev_wallet
                  AND b.block - t.create_block <= 5) AS dev_buy_bnb
        FROM tokens t
        INNER JOIN token_buyers b ON b.token_addr = t.token_addr
        WHERE b.block - t.create_block <= 3
        GROUP BY t.token_addr, t.create_block, t.dev_wallet
        HAVING bnb_b3 >= 1.0
    """).result_rows
    print(f"  {len(rows):,} tokens with ≥1 BNB by block 3 ({time.time()-t0:.0f}s)")
    meta = {r[0]: {"cb": r[1], "bnb_b3": float(r[2]), "dev_buy": float(r[3])}
            for r in rows}

    # 2. Pull event windows
    print("[2/3] Pulling event windows…")
    t1 = time.time()
    BATCH = 1500
    events_by_tok = {}
    addrs = list(meta.keys())
    for i in range(0, len(addrs), BATCH):
        batch = addrs[i:i+BATCH]
        toks = "','".join(batch)
        ev = c.query(f"""
            SELECT b.token_addr, b.block,
                   toFloat64(b.quote_in) AS qi, toFloat64(b.tokens_out) AS toa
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
        if (i // BATCH) % 5 == 0:
            print(f"  batch {i//BATCH+1}/{(len(addrs)-1)//BATCH+1} "
                  f"({time.time()-t1:.0f}s)", flush=True)
    print(f"  events loaded ({time.time()-t1:.0f}s)")

    # block-span for $/day
    cbs = [m["cb"] for m in meta.values()]
    span_days = max(1, int((max(cbs) - min(cbs)) * 0.45 / 86400))

    # 3. Grid: fill bucket × exit config, pl; dev-buy stack
    print("[3/3] Simulating grid…")
    results = []
    for (flo, fhi) in FILL_BUCKETS:
        for (arm, trail) in EXIT_GRID:
            for require_dev in (False, True):
                recs = []
                for tok, mi in meta.items():
                    if not (flo <= mi["bnb_b3"] < fhi):
                        continue
                    if require_dev and mi["dev_buy"] < 1.0:
                        continue
                    evs = events_by_tok.get(tok, [])
                    cb = mi["cb"]
                    entry = next((e for e in evs if e[0] - cb >= ENTRY_OFFSET), None)
                    if not entry:
                        continue
                    em = mcap(entry[1], entry[2])
                    if em <= 0:
                        continue
                    eb = entry[0]
                    post = [(q, to) for (blk, q, to) in evs
                            if blk > eb and blk - eb <= MAX_HOLD_BLK]
                    pnl, reason = sim_adaptive(post, em, arm, trail)
                    recs.append(pnl)
                n = len(recs)
                if n < 30:
                    continue
                total = sum(recs)
                wins = sum(1 for p in recs if p > 0)
                results.append({
                    "fill": f"{flo:g}-{fhi:g}" if fhi < 1e8 else f"{flo:g}+",
                    "arm": arm, "trail": trail, "dev1": require_dev,
                    "n": n, "total": total, "per_trade": total/n,
                    "win_pct": 100*wins/n, "per_day": total/span_days,
                })

    results.sort(key=lambda r: -r["per_day"])

    md = ["# Track 7: FILL_RATE backtest (mechanical, no wallet copy) — 2026-05-15\n"]
    md.append(f"Entry: token bonded ≥ FILL BNB by block 3 → enter at block 4 "
              f"(+1 after signal). Adaptive trail exit, SL=−30%, max 200 blk.")
    md.append(f"Sample block-span ≈ {span_days} days. Position 0.03 BNB.\n")
    md.append("## Grid (sorted by $/day)\n")
    md.append("| Fill BNB/3blk | dev≥1 | arm | trail | Trades | Win % | $/trade | Total | $/day |")
    md.append("|---|---|---|---|---|---|---|---|---|")
    for r in results:
        md.append(f"| {r['fill']} | {'Y' if r['dev1'] else '·'} | "
                  f"+{int(r['arm']*100)}% | {int(r['trail']*100)}% | {r['n']:,} | "
                  f"{r['win_pct']:.1f}% | ${r['per_trade']:+.2f} | "
                  f"${r['total']:+,.0f} | ${r['per_day']:+.2f} |")
    md.append("")
    best = results[0] if results else None
    if best:
        md.append(f"## Best: fill {best['fill']} dev1={best['dev1']} "
                  f"arm+{int(best['arm']*100)}% trail{int(best['trail']*100)}%\n")
        md.append(f"- {best['n']:,} trades, {best['win_pct']:.1f}% win, "
                  f"${best['per_trade']:+.2f}/trade")
        md.append(f"- **${best['per_day']:+.2f}/day at 0.03 BNB** "
                  f"(live 50-70% → ${best['per_day']*0.5:+.0f} to "
                  f"${best['per_day']*0.7:+.0f}/day)\n")
    md.append("## vs PORTFOLIO_KOPY\n")
    md.append("PORTFOLIO_KOPY: $52/day backtest, copy-based, D-dependent.")
    md.append("FILL_RATE: mechanical, NO wallet dependency, no copy-latency — "
              "but enters at block 4 after the +30% block-3 pump.")

    OUT_MD.write_text("\n".join(md))
    print(f"\nMD: {OUT_MD}")
    print(f"Span ≈ {span_days} days")
    print("\n=== Top 12 by $/day ===")
    for r in results[:12]:
        print(f"  fill={r['fill']:<6} dev1={'Y' if r['dev1'] else 'N'} "
              f"arm+{int(r['arm']*100)}% tr{int(r['trail']*100)}%: "
              f"n={r['n']:>5} win={r['win_pct']:>4.1f}% "
              f"$/tr=${r['per_trade']:+.2f} $/day=${r['per_day']:+.2f}")


if __name__ == "__main__":
    main()
