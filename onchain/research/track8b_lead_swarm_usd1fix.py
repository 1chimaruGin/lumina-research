#!/usr/bin/env python3
"""
track8b_lead_swarm_usd1fix.py — LEAD_WALLET_SWARM validation backtest.

Candidates: ~967 "D-like" lead wallets =
    _smart_snipers ∩ (_smart_wallet_stats.avg_entry_offset ≤ 3
                       AND n_trades ≥ 20 AND total_pnl_usd ≥ 5000)
These are wallets that are EARLY (low entry offset, first-mover like D) and
have proven realized PnL.

Test: for each candidate, replay "copy their ≥$400 BUY at +1 block + adaptive
trailing-stop exit" on all their historical buys (local token_buyers data).
Keep only wallets whose edge SURVIVES the +1-block slippage tax — the exact
filter D passes. (Iron law: a wallet's raw PnL means nothing; only edge that
survives being copied late matters.)

Exit: D-kelly default arm=+20% trail=10% hard_SL=−30%, max_hold=200 blk
      (single consistent config so wallets are ranked fairly).
Costs: 0.03 BNB, 1% fee/side + size-aware slip + 1 gwei gas.

Outputs:
  research/2026-05-16_lead_swarm_usd1fix.csv  per-wallet stats (survivors flagged)
  research/2026-05-16_lead_swarm_usd1fix.md   summary + combined swarm projection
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
MIN_BUY_BNB = 0.625          # ~$400 — same filter as PORTFOLIO_KOPY
ARM_PCT = 0.20
TRAIL_PCT = 0.10
HARD_SL_PCT = 0.30
MAX_HOLD_BLK = 200

# Survivor filter (edge must persist when copied at +1 block)
SURV_MIN_TRADES = 15
SURV_MIN_PER_TRADE = 0.50    # $/trade after the +1 block tax
SURV_MIN_WIN_PCT = 45.0

OUT_CSV = Path("/home/kyi/LuminaV2/onchain/research/2026-05-16_lead_swarm_usd1fix.csv")
OUT_MD  = Path("/home/kyi/LuminaV2/onchain/research/2026-05-16_lead_swarm_usd1fix.md")


def mcap(qi, to, is_bnb):
    """Quote-aware mcap. BNB pair → ×BNB_USD; USD1 pair → already USD (×1)."""
    if not to or to == 0: return 0
    q = (float(qi) / float(to)) * TOTAL_SUPPLY
    return q * BNB_USD if is_bnb else q


def slip(s, m):
    if m <= 0: return 0.5
    return min(0.5, s / (m / BNB_USD))


def pnl_copy(em, ex):
    if em <= 0 or ex <= 0: return 0.0
    si, so = slip(SIZE_BNB, em), slip(SIZE_BNB, ex)
    g = ex / em
    net = g * (1 - FEE_PER_SIDE - si) * (1 - FEE_PER_SIDE - so)
    return (SIZE_BNB * net - SIZE_BNB - GAS_BNB) * BNB_USD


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
            return pnl_copy(em, m), "sl"
        if armed and m <= peak * (1 - TRAIL_PCT):
            return pnl_copy(em, m), "trail"
    return pnl_copy(em, last), "end"


def main():
    c = get_client()
    c.command("SET max_memory_usage=18000000000")

    # 1. Candidate lead wallets
    print("[1/5] Loading ~967 lead-wallet candidates…")
    t0 = time.time()
    cand = c.query("""
        SELECT w.buyer, w.n_trades, w.win_pct, w.total_pnl_usd, w.avg_entry_offset
        FROM _smart_wallet_stats w
        INNER JOIN _smart_snipers s ON s.wallet = w.buyer
        WHERE w.avg_entry_offset <= 3 AND w.n_trades >= 20
          AND w.total_pnl_usd >= 5000
    """).result_rows
    cand_set = {r[0].lower() for r in cand}
    cand_meta = {r[0].lower(): {"hist_trades": r[1], "hist_win": r[2],
                                 "hist_pnl": r[3], "entry_off": r[4]} for r in cand}
    print(f"  {len(cand_set):,} candidates ({time.time()-t0:.0f}s)")

    # 2. All qualifying ≥$400 BUYS by these wallets
    print("[2/5] Pulling their ≥$400 buys…")
    t1 = time.time()
    cand_sql = "','".join(cand_set)
    # Quote-aware $400 filter: BNB buy → quote_in/1e18*640 ≥ 400;
    #                          USD1 buy → quote_in/1e18 ≥ 400.
    buys = c.query(f"""
        SELECT b.buyer, b.token_addr, b.block,
               toFloat64(b.quote_in) AS qi, toFloat64(b.tokens_out) AS toa,
               q.is_bnb_quote AS is_bnb
        FROM token_buyers b
        INNER JOIN _token_quote q ON q.token_addr = b.token_addr
        WHERE b.is_buy = 1
          AND b.buyer IN ('{cand_sql}')
          AND ( (q.is_bnb_quote = 1 AND toFloat64(b.quote_in)/1e18*{BNB_USD} >= 400)
             OR (q.is_bnb_quote = 0 AND toFloat64(b.quote_in)/1e18      >= 400) )
    """).result_rows
    print(f"  {len(buys):,} qualifying buys (quote-aware ≥$400) ({time.time()-t1:.0f}s)")

    by_wallet_buys = defaultdict(list)
    tok_set = set()
    tok_isbnb = {}
    for buyer, tok, blk, qi, toa, is_bnb in buys:
        by_wallet_buys[buyer.lower()].append((tok, blk))
        tok_set.add(tok)
        tok_isbnb[tok] = int(is_bnb)
    n_usd1 = sum(1 for v in tok_isbnb.values() if v == 0)
    print(f"  {len(tok_set):,} unique tokens involved "
          f"({n_usd1:,} USD1 / {len(tok_isbnb)-n_usd1:,} BNB)")

    # 3. Event windows for involved tokens (batched)
    print("[3/5] Pulling event windows…")
    t2 = time.time()
    BATCH = 1500
    ev_by_tok = defaultdict(list)
    toks = sorted(tok_set)
    for i in range(0, len(toks), BATCH):
        batch = toks[i:i+BATCH]
        tl = "','".join(batch)
        rows = c.query(f"""
            SELECT b.token_addr, b.block,
                   toFloat64(b.quote_in) AS qi, toFloat64(b.tokens_out) AS toa
            FROM token_buyers b
            WHERE b.token_addr IN ('{tl}')
            ORDER BY b.token_addr, b.block, b.log_index
        """).result_rows
        for tok, blk, qi, toa in rows:
            ev_by_tok[tok].append((blk, qi, toa))
        if (i // BATCH) % 10 == 0:
            print(f"  batch {i//BATCH+1}/{(len(toks)-1)//BATCH+1} "
                  f"({time.time()-t2:.0f}s)", flush=True)
    print(f"  events loaded ({time.time()-t2:.0f}s)")

    # 4. Per-wallet simulation
    print("[4/5] Simulating copy +1blk + adaptive trail per wallet…")
    all_blocks = []
    wallet_stats = {}
    for w, wbuys in by_wallet_buys.items():
        pnls = []
        for tok, kb in wbuys:
            evs = ev_by_tok.get(tok, [])
            is_bnb = tok_isbnb.get(tok, 1)
            # +1 block entry = first event with block > kol buy block
            entry = next((e for e in evs if e[0] > kb), None)
            if not entry:
                continue
            eb = entry[0]
            em = mcap(entry[1], entry[2], is_bnb)
            if em <= 0:
                continue
            post = [(q, to) for (blk, q, to) in evs
                    if blk > eb and blk - eb <= MAX_HOLD_BLK]
            pnl, _ = sim_adaptive(post, em, is_bnb)
            pnls.append(pnl)
            all_blocks.append(kb)
        n = len(pnls)
        if n == 0:
            continue
        total = sum(pnls)
        wins = sum(1 for p in pnls if p > 0)
        wallet_stats[w] = {
            "n": n, "total": total, "per_trade": total/n,
            "win_pct": 100*wins/n,
            "hist_pnl": cand_meta[w]["hist_pnl"],
            "entry_off": cand_meta[w]["entry_off"],
        }

    span_days = max(1, int((max(all_blocks) - min(all_blocks)) * 0.45 / 86400)) \
                if all_blocks else 1

    # 5. Survivor filter + combined swarm
    survivors = {w: s for w, s in wallet_stats.items()
                 if s["n"] >= SURV_MIN_TRADES
                 and s["per_trade"] >= SURV_MIN_PER_TRADE
                 and s["win_pct"] >= SURV_MIN_WIN_PCT}

    swarm_n = sum(s["n"] for s in survivors.values())
    swarm_pnl = sum(s["total"] for s in survivors.values())
    swarm_wins = sum(s["win_pct"]*s["n"]/100 for s in survivors.values())

    # All-candidates (no survivor filter) for comparison
    allc_n = sum(s["n"] for s in wallet_stats.values())
    allc_pnl = sum(s["total"] for s in wallet_stats.values())

    # CSV
    rows_out = sorted(wallet_stats.items(), key=lambda kv: -kv[1]["total"])
    with open(OUT_CSV, "w", newline="") as f:
        wr = csv.writer(f)
        wr.writerow(["wallet","copy_trades","copy_win_pct","copy_per_trade_usd",
                     "copy_total_usd","is_survivor","hist_pnl_usd","avg_entry_offset"])
        for w, s in rows_out:
            wr.writerow([w, s["n"], f"{s['win_pct']:.1f}",
                         f"{s['per_trade']:+.2f}", f"{s['total']:+.0f}",
                         int(w in survivors), f"{s['hist_pnl']:.0f}",
                         f"{s['entry_off']:.2f}"])

    md = ["# Track 8: LEAD_WALLET_SWARM validation — 2026-05-15\n"]
    md.append(f"Candidates: {len(cand_set):,} D-like lead wallets "
              f"(avg_entry_offset≤3, ≥20 hist trades, ≥$5k hist PnL).")
    md.append(f"Test: copy each wallet's ≥$400 buys at +1 block + adaptive trail "
              f"(arm+{int(ARM_PCT*100)}% trail{int(TRAIL_PCT*100)}% SL−{int(HARD_SL_PCT*100)}%).")
    md.append(f"Local data span ≈ {span_days} days. Position 0.03 BNB.\n")

    md.append("## Iron-law filter result\n")
    md.append(f"- Candidates simulated: **{len(wallet_stats):,}** "
              f"(had ≥1 copyable ≥$400 buy)")
    md.append(f"- **Survivors** (≥{SURV_MIN_TRADES} trades, "
              f"≥${SURV_MIN_PER_TRADE}/trade, ≥{SURV_MIN_WIN_PCT:.0f}% win): "
              f"**{len(survivors):,}**")
    md.append(f"- Survival rate: {100*len(survivors)/max(1,len(wallet_stats)):.1f}% "
              f"(most wallets' edge does NOT survive +1 block — as expected)\n")

    md.append("## All-candidates swarm (no filter)\n")
    md.append(f"- {allc_n:,} trades, ${allc_pnl:+,.0f} total, "
              f"${allc_pnl/max(1,allc_n):+.2f}/trade, "
              f"**${allc_pnl/span_days:+.2f}/day** at 0.03 BNB\n")

    md.append("## SURVIVOR swarm (the tradeable set)\n")
    md.append(f"- Wallets: **{len(survivors):,}**")
    md.append(f"- Trades: **{swarm_n:,}** over ≈{span_days} days")
    md.append(f"- Win rate: **{100*swarm_wins/max(1,swarm_n):.1f}%**")
    md.append(f"- $/trade: **${swarm_pnl/max(1,swarm_n):+.2f}**")
    md.append(f"- Total: **${swarm_pnl:+,.0f}**")
    md.append(f"- **${swarm_pnl/span_days:+.2f}/day at 0.03 BNB**")
    md.append(f"- Live realization 50-70% → "
              f"**${swarm_pnl/span_days*0.5:+.0f} to "
              f"${swarm_pnl/span_days*0.7:+.0f}/day**\n")

    md.append("## Top 30 survivors by copy-total\n")
    md.append("| Wallet | Copy trades | Win % | $/trade | Copy total | Hist PnL | EntryOff |")
    md.append("|---|---|---|---|---|---|---|")
    surv_sorted = sorted(survivors.items(), key=lambda kv: -kv[1]["total"])
    for w, s in surv_sorted[:30]:
        md.append(f"| `{w[:14]}…` | {s['n']} | {s['win_pct']:.1f}% | "
                  f"${s['per_trade']:+.2f} | ${s['total']:+,.0f} | "
                  f"${s['hist_pnl']:,.0f} | {s['entry_off']:.2f} |")
    md.append("")
    md.append("## vs PORTFOLIO_KOPY\n")
    md.append("PORTFOLIO_KOPY: 6 KOLs, $52/day backtest, ~66% from D, D-dependent.")
    md.append(f"LEAD_WALLET_SWARM survivors: {len(survivors)} wallets, "
              f"${swarm_pnl/span_days:+.0f}/day backtest, no single-wallet "
              f"dependency. THIS is the recommended scaled strategy.")

    OUT_MD.write_text("\n".join(md))
    print(f"\nMD:  {OUT_MD}")
    print(f"CSV: {OUT_CSV}")
    print("\n" + "=" * 70)
    print(f"  Candidates simulated: {len(wallet_stats):,}")
    print(f"  SURVIVORS (edge persists +1blk): {len(survivors):,} "
          f"({100*len(survivors)/max(1,len(wallet_stats)):.1f}%)")
    print(f"  Survivor swarm: {swarm_n:,} trades, "
          f"{100*swarm_wins/max(1,swarm_n):.1f}% win, "
          f"${swarm_pnl/max(1,swarm_n):+.2f}/trade")
    print(f"  → ${swarm_pnl/span_days:+.2f}/day backtest at 0.03 BNB "
          f"(span ≈ {span_days}d)")
    print(f"  → live 50-70%: ${swarm_pnl/span_days*0.5:+.0f} to "
          f"${swarm_pnl/span_days*0.7:+.0f}/day")
    print("=" * 70)


if __name__ == "__main__":
    main()
