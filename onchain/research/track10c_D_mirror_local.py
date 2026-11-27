#!/usr/bin/env python3
"""
track10b_M_mirror_local.py — D-only +1blk entry / +1blk exit-on-M-sell,
using purely local ClickHouse data (no RPC needed).

Local DB is ~14d stale, so "last 30 days" = the most-recent 30d in local data.
Quote-aware via _token_quote table.

Sizing reported BOTH:
  - fixed 0.03 BNB
  - 5% of D's BNB-equivalent buy, capped at 0.3 BNB
"""
import csv, sys, time
from pathlib import Path
from collections import defaultdict

sys.path.insert(0, "/home/kyi/LuminaV2/onchain/launchpad-snipe/tools")
from db import get_client

D_WALLET = "0x2ce9d43d1cba6ae31d7f07bfe0098dfa2d833373"

BNB_USD = 640.0
SIZE_BNB_FIXED = 0.03
SIZE_FRAC = 0.05
SIZE_CAP_BNB = 0.30
FEE_PER_SIDE = 0.01
GAS_BNB = 0.00056
TOTAL_SUPPLY = 1_000_000_000
MIN_BUY_USD = 400.0
MAX_HOLD_BLK = 1000
DAYS = 30

OUT_MD  = Path("/home/kyi/LuminaV2/onchain/research/2026-05-21_D_mirror_local.md")
OUT_CSV = Path("/home/kyi/LuminaV2/onchain/research/2026-05-21_D_mirror_local.csv")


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


def main():
    c = get_client()
    c.command("SET max_memory_usage=18000000000")

    # Window: last DAYS days in local data
    print(f"[1/3] Loading D's qualifying ≥${MIN_BUY_USD:.0f} buys + sells "
          f"(last {DAYS}d local)…")
    t0 = time.time()
    blk_span = int(DAYS*86400/0.45)
    # Get D's qualifying buys
    buys = c.query(f"""
        WITH dr AS (
          SELECT max(block) - {blk_span} AS lo, max(block) AS hi
          FROM token_buyers WHERE buyer='{D_WALLET}'
        )
        SELECT b.token_addr, b.block,
               toFloat64(b.quote_in) AS qi, toFloat64(b.tokens_out) AS toa,
               q.is_bnb_quote AS is_bnb
        FROM token_buyers b
        INNER JOIN _token_quote q ON q.token_addr = b.token_addr, dr
        WHERE b.buyer='{D_WALLET}' AND b.is_buy=1
          AND b.block BETWEEN dr.lo AND dr.hi
          AND ((q.is_bnb_quote=1 AND toFloat64(b.quote_in)/1e18*{BNB_USD}>={MIN_BUY_USD})
            OR (q.is_bnb_quote=0 AND toFloat64(b.quote_in)/1e18>={MIN_BUY_USD}))
        ORDER BY b.block
    """).result_rows
    print(f"  {len(buys)} qualifying buys ({time.time()-t0:.1f}s)")
    if not buys:
        print("No buys, exit"); return

    tok_set = {r[0] for r in buys}
    # Get D's sells on those tokens
    toks_sql = "','".join(tok_set)
    sells = c.query(f"""
        SELECT token_addr, block FROM token_buyers
        WHERE buyer='{D_WALLET}' AND is_buy=0
          AND token_addr IN ('{toks_sql}')
        ORDER BY token_addr, block
    """).result_rows
    sells_by_tok = defaultdict(list)
    for tok, blk in sells:
        sells_by_tok[tok].append(blk)
    print(f"  D sells on involved tokens: {len(sells)}")

    # Get token events (block window from each token's first D buy onward)
    print("[2/3] Pulling event windows from token_buyers…")
    t1 = time.time()
    # Use the earliest D buy block per token as start
    first_buy_per_tok = {}
    for tok, blk, *_ in buys:
        if tok not in first_buy_per_tok or blk < first_buy_per_tok[tok]:
            first_buy_per_tok[tok] = blk
    # Batch fetch events: all events for these tokens within MAX_HOLD blocks of first D buy
    evs_by_tok = defaultdict(list)
    BATCH = 1500
    tok_list = sorted(tok_set)
    for i in range(0, len(tok_list), BATCH):
        bb = tok_list[i:i+BATCH]
        tl = "','".join(bb)
        # CH UNION: we want events per-token, block_window relative to first_buy
        # Simpler: fetch all events for the token, filter in Python by block <= first_buy + MAX_HOLD
        rows = c.query(f"""
            SELECT token_addr, block,
                   toFloat64(quote_in) AS qi, toFloat64(tokens_out) AS toa
            FROM token_buyers
            WHERE token_addr IN ('{tl}')
            ORDER BY token_addr, block, log_index
        """).result_rows
        for tok, blk, qi, toa in rows:
            fb = first_buy_per_tok.get(tok)
            if fb is None: continue
            if blk - fb > MAX_HOLD_BLK + 5: continue
            evs_by_tok[tok].append((blk, qi, toa))
    n_evs = sum(len(v) for v in evs_by_tok.values())
    print(f"  {n_evs:,} events loaded ({time.time()-t1:.1f}s)")

    # [3/3] simulate
    print("[3/3] Simulating +1 entry / +1 M-sell exit…")
    records = []
    blocks = []
    for tok, mb, qi, toa, is_bnb in buys:
        evs = evs_by_tok.get(tok, [])
        entry = next((e for e in evs if e[0] > mb), None)
        if not entry: continue
        eb = entry[0]
        em = mcap(entry[1], entry[2], is_bnb)
        if em <= 0: continue
        # find D sell with block > mb
        m_sell_blk = None
        for sb in sells_by_tok.get(tok, []):
            if sb > mb:
                m_sell_blk = sb
                break
        exit_mcap = None
        exit_reason = "no_sell_timeout"
        if m_sell_blk is not None:
            ex_ev = next((e for e in evs
                          if e[0] > m_sell_blk and e[0] - eb <= MAX_HOLD_BLK), None)
            if ex_ev:
                exit_mcap = mcap(ex_ev[1], ex_ev[2], is_bnb)
                exit_reason = "mirror_sell+1"
        if exit_mcap is None or exit_mcap <= 0:
            # timeout: last event within window
            last = None
            for blk, q, to in evs:
                if blk <= eb: continue
                if blk - eb > MAX_HOLD_BLK: break
                last = (q, to)
            if last:
                exit_mcap = mcap(last[0], last[1], is_bnb)
                exit_reason = "timeout_last_mcap"
            else:
                continue

        # quote-aware kol_buy_bnb_eq
        raw = qi/1e18
        kol_bnb_eq = raw if is_bnb else raw/BNB_USD
        size_prop = min(SIZE_CAP_BNB, SIZE_FRAC * kol_bnb_eq)
        pnl_fix = pnl_size(em, exit_mcap, SIZE_BNB_FIXED)
        pnl_prop = pnl_size(em, exit_mcap, size_prop)
        records.append({
            "buy_block": mb, "token": tok,
            "is_bnb": int(is_bnb),
            "buy_usd": round(raw*BNB_USD if is_bnb else raw, 2),
            "buy_bnb_eq": round(kol_bnb_eq, 4),
            "entry_mcap": round(em, 2),
            "exit_mcap": round(exit_mcap, 2),
            "exit_reason": exit_reason,
            "size_fixed_bnb": SIZE_BNB_FIXED,
            "pnl_fixed_usd": round(pnl_fix, 2),
            "size_prop_bnb": round(size_prop, 4),
            "pnl_prop_usd": round(pnl_prop, 2),
        })
        blocks.append(mb)

    n = len(records)
    if n == 0:
        print("No simulatable trades"); return
    span_days = max(1, int((max(blocks)-min(blocks))*0.45/86400))

    with open(OUT_CSV, "w", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=list(records[0].keys()))
        wr.writeheader(); wr.writerows(records)

    tot_fix = sum(r["pnl_fixed_usd"] for r in records)
    w_fix = sum(1 for r in records if r["pnl_fixed_usd"] > 0)
    tot_prop = sum(r["pnl_prop_usd"] for r in records)
    w_prop = sum(1 for r in records if r["pnl_prop_usd"] > 0)
    reasons = defaultdict(int)
    for r in records: reasons[r["exit_reason"]] += 1

    md = [f"# Track 10b: D-only mirror exit (local CH, last {DAYS}d) — 2026-05-21\n"]
    md.append(f"Strategy: +1 block entry after D's BUY ≥${MIN_BUY_USD:.0f} (quote-aware), ")
    md.append(f"+1 block exit after D's SELL (or timeout at {MAX_HOLD_BLK} blocks).\n")
    md.append(f"Local DB span (~14d stale of today). Block-span of trades ≈ {span_days} days.")
    md.append(f"Sample: **{n} simulatable copy trades**.\n")
    md.append("## Exit-reason breakdown\n")
    md.append("| Reason | Trades |")
    md.append("|---|---|")
    for k, v in sorted(reasons.items(), key=lambda x: -x[1]):
        md.append(f"| {k} | {v} |")
    md.append("")
    md.append("## Results\n")
    md.append("| Sizing | Total PnL | $/trade | Win % | $/day backtest |")
    md.append("|---|---|---|---|---|")
    md.append(f"| **fixed 0.03 BNB** | ${tot_fix:+,.2f} | ${tot_fix/n:+.2f} | "
              f"{100*w_fix/n:.1f}% | **${tot_fix/span_days:+.2f}** |")
    md.append(f"| **5% prop (cap 0.3 BNB)** | ${tot_prop:+,.2f} | ${tot_prop/n:+.2f} | "
              f"{100*w_prop/n:.1f}% | **${tot_prop/span_days:+.2f}** |")
    md.append("")
    md.append("## vs PORTFOLIO_KOPY's D-only (adaptive trail, 30d)\n")
    md.append("PORTFOLIO_KOPY D (adaptive trail arm=+15% trail=10% SL=-30%): 117 trades, ")
    md.append("54.7% win, $+0.09/trade, $+10 total → ~$0.33/day (noise).")
    md.append("This run: mirror-M-sell exit (no adaptive logic).")
    OUT_MD.write_text("\n".join(md))

    print(f"\nMD:  {OUT_MD}")
    print(f"CSV: {OUT_CSV}\n")
    print("=" * 60)
    print(f"  D-mirror trades: {n}  over ≈{span_days}d local")
    print(f"  fixed 0.03 BNB:  total=${tot_fix:+,.2f}  $/trade=${tot_fix/n:+.2f}  "
          f"win={100*w_fix/n:.1f}%  $/day=${tot_fix/span_days:+.2f}")
    print(f"  5% prop (0.3cap): total=${tot_prop:+,.2f}  $/trade=${tot_prop/n:+.2f}  "
          f"win={100*w_prop/n:.1f}%  $/day=${tot_prop/span_days:+.2f}")
    print(f"  exits: {dict(reasons)}")
    print("=" * 60)


if __name__ == "__main__":
    main()
