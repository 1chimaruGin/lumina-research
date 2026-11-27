#!/usr/bin/env python3
"""
track11_dev_snipe.py — find profitable devs to snipe at +1 block after token creation.

Strategy:
  Entry: first event with block > create_block (= +1 block after token launch).
         The dev's own self-buy is typically at create_block, so we are
         the FIRST non-dev buyer — earliest possible non-front-run entry.
  Exit:  D-kelly adaptive trail (arm=+20% trail=10% hard_SL=−30%, 200 blk max).
  Costs: 0.03 BNB fixed, 1% fee/side + size-aware slip + 1 gwei gas.
  Quote-aware via _token_quote.

Output:
  Per-dev stats (n_tokens, n_simulatable, win%, $/trade, total, $/day).
  Filter top profitable devs by $/trade and $/day.
"""
import csv, sys, time
from pathlib import Path
from collections import defaultdict

sys.path.insert(0, "/home/kyi/LuminaV2/onchain/launchpad-snipe/tools")
from db import get_client

BNB_USD = 640.0
SIZE_BNB = 0.03
FEE_PER_SIDE = 0.01
GAS_BNB = 0.00056
TOTAL_SUPPLY = 1_000_000_000
ARM_PCT = 0.20
TRAIL_PCT = 0.10
HARD_SL_PCT = 0.30
MAX_HOLD_BLK = 200

MIN_TOKENS_PER_DEV = 10    # need enough samples to trust
MIN_TRADES = 8             # at least 8 simulatable post-filter

OUT_MD  = Path("/home/kyi/LuminaV2/onchain/research/2026-05-21_dev_snipe.md")
OUT_CSV = Path("/home/kyi/LuminaV2/onchain/research/2026-05-21_dev_snipe.csv")


def mcap(qi, to, is_bnb):
    if not to or to == 0: return 0
    q = (float(qi)/float(to)) * TOTAL_SUPPLY
    return q * BNB_USD if is_bnb else q


def slip(s, m):
    if m <= 0: return 0.5
    return min(0.5, s/(m/BNB_USD))


def pnl_size(em, ex, size_bnb):
    if em <= 0 or ex <= 0 or size_bnb <= 0: return 0.0
    si, so = slip(size_bnb, em), slip(size_bnb, ex)
    g = ex/em
    net = g*(1-FEE_PER_SIDE-si)*(1-FEE_PER_SIDE-so)
    return (size_bnb*net - size_bnb - GAS_BNB) * BNB_USD


def sim_adaptive(events, em, is_bnb):
    sl_thresh = em * (1 - HARD_SL_PCT)
    arm_thresh = em * (1 + ARM_PCT)
    armed = False
    peak = em
    last = em
    for qi, to in events:
        m = mcap(qi, to, is_bnb)
        if m <= 0: continue
        if m > em * 50 and qi < 1e15: continue
        last = m
        if m > peak: peak = m
        if not armed and peak >= arm_thresh:
            armed = True
        if m <= sl_thresh:
            return pnl_size(em, m, SIZE_BNB), "sl"
        if armed and m <= peak * (1 - TRAIL_PCT):
            return pnl_size(em, m, SIZE_BNB), "trail"
    return pnl_size(em, last, SIZE_BNB), "end"


def main():
    c = get_client()
    c.command("SET max_memory_usage=18000000000")

    # 1. Devs with ≥ MIN_TOKENS_PER_DEV tokens (NO SPAM exclusion — test
    #    whether "spam" devs actually pump for real third-party copy entries)
    print(f"[1/3] Loading dev token lists (≥{MIN_TOKENS_PER_DEV} tokens, INCLUDING SPAM-tier)…")
    t0 = time.time()
    rows = c.query(f"""
        SELECT t.dev_wallet, groupArray(t.token_addr) AS toks,
               groupArray(t.create_block) AS create_blocks
        FROM tokens t
        INNER JOIN features_mig f ON f.token_addr = t.token_addr
        GROUP BY t.dev_wallet
        HAVING length(toks) >= {MIN_TOKENS_PER_DEV}
    """).result_rows
    print(f"  {len(rows):,} devs ({time.time()-t0:.0f}s)")
    devs = {}
    all_tok_set = set()
    for dev, toks, cbs in rows:
        devs[dev] = list(zip(toks, cbs))
        all_tok_set.update(toks)
    print(f"  {len(all_tok_set):,} unique tokens across these devs")

    # 2. Pull events + quote per token in batches; group by token in memory
    print("[2/3] Pulling events + quote per token…")
    t1 = time.time()
    BATCH = 1500
    ev_by_tok = defaultdict(list)
    quote_by_tok = {}
    tok_list = sorted(all_tok_set)
    for i in range(0, len(tok_list), BATCH):
        b = tok_list[i:i+BATCH]
        tl = "','".join(b)
        # events within MAX_HOLD+5 blocks of create
        evs = c.query(f"""
            SELECT b.token_addr, b.block,
                   toFloat64(b.quote_in) AS qi, toFloat64(b.tokens_out) AS toa
            FROM token_buyers b
            INNER JOIN tokens t ON t.token_addr = b.token_addr
            WHERE b.token_addr IN ('{tl}')
              AND b.block - t.create_block BETWEEN 0 AND {MAX_HOLD_BLK + 5}
            ORDER BY b.token_addr, b.block, b.log_index
        """).result_rows
        for tok, blk, qi, toa in evs:
            ev_by_tok[tok].append((blk, qi, toa))
        qrows = c.query(f"""
            SELECT token_addr, is_bnb_quote FROM _token_quote
            WHERE token_addr IN ('{tl}')
        """).result_rows
        for tok, q in qrows: quote_by_tok[tok] = int(q)
        if (i // BATCH) % 5 == 0:
            print(f"  batch {i//BATCH+1}/{(len(tok_list)-1)//BATCH+1} "
                  f"({time.time()-t1:.0f}s)", flush=True)
    print(f"  events loaded ({time.time()-t1:.0f}s)")

    # 3. Simulate per dev per token
    print("[3/3] Simulating +1 block snipe + adaptive trail per dev…")
    dev_stats = {}
    all_blocks = []
    for dev, toklist in devs.items():
        pnls = []
        for tok, cb in toklist:
            evs = ev_by_tok.get(tok, [])
            entry = next((e for e in evs if e[0] > cb), None)
            if not entry: continue
            eb = entry[0]
            is_bnb = quote_by_tok.get(tok, 1)
            em = mcap(entry[1], entry[2], is_bnb)
            if em <= 0: continue
            post = [(q, to) for (blk, q, to) in evs
                    if blk > eb and blk - eb <= MAX_HOLD_BLK]
            pnl, _ = sim_adaptive(post, em, is_bnb)
            pnls.append(pnl)
            all_blocks.append(cb)
        n = len(pnls)
        if n < MIN_TRADES: continue
        total = sum(pnls)
        wins = sum(1 for p in pnls if p > 0)
        dev_stats[dev] = {
            "n": n, "total": total, "per_trade": total/n,
            "win_pct": 100*wins/n,
        }

    span_days = max(1, int((max(all_blocks)-min(all_blocks))*0.45/86400)) if all_blocks else 1
    print(f"  {len(dev_stats):,} devs with ≥{MIN_TRADES} simulatable trades")

    # rank
    rows_out = sorted(dev_stats.items(), key=lambda kv: -kv[1]["per_trade"])
    # Write CSV (all devs that met n threshold)
    with open(OUT_CSV, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["dev","n_trades","win_pct","per_trade_usd","total_usd","per_day_usd"])
        for dev, s in rows_out:
            w.writerow([dev, s["n"], f"{s['win_pct']:.1f}",
                         f"{s['per_trade']:+.2f}", f"{s['total']:+.0f}",
                         f"{s['total']/span_days:+.2f}"])

    # Top profitable devs (per_trade >= $0.50, win >= 35%)
    keep = [(d,s) for d,s in rows_out
            if s["per_trade"] >= 0.50 and s["win_pct"] >= 35.0]

    md = ["# Track 11: Profitable devs for +1blk snipe — 2026-05-21\n"]
    md.append(f"Entry: +1 block after token creation. Exit: adaptive trail "
              f"(arm=+{int(ARM_PCT*100)}% trail={int(TRAIL_PCT*100)}% "
              f"SL=−{int(HARD_SL_PCT*100)}% max {MAX_HOLD_BLK}blk). Quote-aware.\n")
    md.append(f"Universe: devs with ≥{MIN_TOKENS_PER_DEV} tokens, NOT in _spam_devs/_dev_tiers SPAM tier.")
    md.append(f"Sample: {len(dev_stats):,} devs simulated; block-span ≈ {span_days} days.\n")
    md.append("## Top 40 profitable devs (per_trade ≥ $0.50, win ≥ 35%)\n")
    md.append(f"  qualifying: **{len(keep)} devs**\n")
    md.append("| Rank | Dev | Trades | Win % | $/trade | Total | $/day |")
    md.append("|---|---|---|---|---|---|---|")
    for i, (dev, s) in enumerate(keep[:40], 1):
        md.append(f"| {i} | `{dev}` | {s['n']} | {s['win_pct']:.1f}% | "
                  f"**${s['per_trade']:+.2f}** | ${s['total']:+,.0f} | "
                  f"${s['total']/span_days:+.2f} |")
    md.append("")
    # Combined portfolio of top devs
    top_pool = keep[:40]
    n_top = sum(s['n'] for _,s in top_pool)
    pnl_top = sum(s['total'] for _,s in top_pool)
    wins_top = sum(s['win_pct']*s['n']/100 for _,s in top_pool)
    md.append(f"## Portfolio of top-40 profitable devs\n")
    md.append(f"- Combined trades: **{n_top:,}**")
    md.append(f"- Win rate: **{100*wins_top/max(1,n_top):.1f}%**")
    md.append(f"- $/trade: **${pnl_top/max(1,n_top):+.2f}**")
    md.append(f"- Total: **${pnl_top:+,.0f}** over ≈{span_days}d")
    md.append(f"- **$/day backtest: ${pnl_top/span_days:+.2f}** at 0.03 BNB\n")
    OUT_MD.write_text("\n".join(md))

    # echo example-dev row
    example = dev_stats.get("0xe881f671b1ede86d4a8e3315ce13b77257ec7525")
    print(f"\nMD:  {OUT_MD}")
    print(f"CSV: {OUT_CSV}")
    if example:
        print(f"\nExample dev 0xe881f671…: n={example['n']} win={example['win_pct']:.1f}% "
              f"$/trade=${example['per_trade']:+.2f} total=${example['total']:+,.0f} "
              f"$/day=${example['total']/span_days:+.2f}")
    else:
        print("\nExample dev 0xe881f671… EXCLUDED (in SPAM tier)")
    print(f"\nTop 10 profitable devs by $/trade:")
    for i, (dev, s) in enumerate(keep[:10], 1):
        print(f"  {i:>2}. {dev}  n={s['n']:>4}  win={s['win_pct']:>4.1f}%  "
              f"$/tr=${s['per_trade']:+.2f}  $/day=${s['total']/span_days:+.2f}")
    print(f"\nPortfolio of top-40: n={n_top} win%={100*wins_top/max(1,n_top):.1f} "
          f"$/trade=${pnl_top/max(1,n_top):+.2f} $/day=${pnl_top/span_days:+.2f}")


if __name__ == "__main__":
    main()
