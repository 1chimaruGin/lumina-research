"""
d_copy_mirror_sells.py — copy D's BUY at +1 block, mirror D's SELL ratio at +1/+2 block.

For each D BUY event where qi_bnb * BNB_USD >= $400:
  - Enter at +1 block (first event after D's buy block)
  - Track D's subsequent SELL events
  - At each D sell, compute D's sell-ratio = sell_tokens / (D's pos before this sell)
  - We sell the same proportion of OUR remaining position at +sell_delay blocks
  - Gas charged per sell event
  - If D never fully exits, timeout-exit remainder at last seen mcap

Output:
  research/2026-05-12_d_mirror_sells.csv (per-trade detail)
  research/2026-05-12_d_mirror_sells_findings.md (summary)
"""
import csv, sys, time
from pathlib import Path
from collections import defaultdict
from datetime import timezone, timedelta

sys.path.insert(0, "/home/kyi/LuminaV2/onchain/launchpad-snipe/tools")
from db import get_client

D_WALLET = "0x2ce9d43d1cba6ae31d7f07bfe0098dfa2d833373"
BNB_USD       = 640.0
SIZE_BNB      = 0.03
FEE_PER_SIDE  = 0.01
GAS_BNB       = 0.00056
TOTAL_SUPPLY  = 1_000_000_000
MIN_KOL_USD   = 400.0
MIN_KOL_BNB   = MIN_KOL_USD / BNB_USD
MAX_HOLD_BLK  = 1000   # ~7.5min — if D hasn't fully exited by then, force-exit

OUT_CSV = Path("/home/kyi/LuminaV2/onchain/research/2026-05-12_d_mirror_sells.csv")
OUT_MD  = Path("/home/kyi/LuminaV2/onchain/research/2026-05-12_d_mirror_sells_findings.md")


def mcap(qi_wei, to_wei):
    if not to_wei or to_wei == 0: return 0
    return (float(qi_wei) / float(to_wei)) * TOTAL_SUPPLY * BNB_USD


def slip(size_bnb, mcap_usd):
    if mcap_usd <= 0: return 0.5
    return min(0.5, size_bnb / (mcap_usd / BNB_USD))


def pnl_partial(em, ex, frac):
    """
    Return realized BNB P&L for selling `frac` of our base SIZE_BNB position.
    Buyer-side slip/fee already paid at entry (charged proportionally here).
    Gas is charged separately by the caller (per-tx).
    """
    if em <= 0 or ex <= 0 or frac <= 0:
        return 0.0
    chunk_bnb = SIZE_BNB * frac
    # Apply entry-side fee + slip proportional, plus exit-side fee + slip on the chunk
    si_full = slip(SIZE_BNB, em)
    so_chunk = slip(chunk_bnb, ex)
    g = ex / em
    proceeds_bnb = chunk_bnb * g * (1 - FEE_PER_SIDE - si_full) * (1 - FEE_PER_SIDE - so_chunk)
    return proceeds_bnb - chunk_bnb


def find_mcap_after(events, target_block):
    """First event at block >= target_block with valid mcap."""
    for blk, _is_buy, qi_wei, to_wei, _buyer in events:
        if blk >= target_block:
            m = mcap(qi_wei, to_wei)
            if m > 0 and not (m > 1e12 and qi_wei < 1e15):  # dust filter
                return m, blk
    return None, None


def simulate_trade(entry_evs_after_buy, d_sell_events_after_entry,
                   entry_mcap, last_event_mcap, sell_delay_blocks):
    """
    Returns (pnl_bnb, n_sells_followed, frac_at_timeout, exit_reason).

    entry_evs_after_buy: list of (blk, is_buy, qi_wei, to_wei, buyer) AFTER our entry
                         used for mcap lookups
    d_sell_events_after_entry: list of (sell_blk, sell_ratio, sell_block_mcap)
                                D's sell events after our entry, with ratios already
                                computed against D's running position.
    entry_mcap: our +1 block mcap (we paid this)
    last_event_mcap: last seen mcap in window (for timeout exit)
    sell_delay_blocks: how many blocks delay before our sell lands
    """
    remaining_frac = 1.0
    pnl_bnb = 0.0
    # Entry gas
    pnl_bnb -= GAS_BNB
    n_sells = 0

    for sell_blk, ratio_of_d, _d_sell_mcap in d_sell_events_after_entry:
        if remaining_frac <= 1e-6:
            break
        # ratio_of_d = % of D's holdings he sold at this event.
        # We sell same proportion of OUR remaining.
        our_chunk_frac = remaining_frac * ratio_of_d
        if our_chunk_frac <= 1e-6:
            continue
        target_block = sell_blk + sell_delay_blocks
        ex_mcap, _ = find_mcap_after(entry_evs_after_buy, target_block)
        if ex_mcap is None:
            ex_mcap = last_event_mcap
        if ex_mcap is None or ex_mcap <= 0:
            continue

        pnl_bnb += pnl_partial(entry_mcap, ex_mcap, our_chunk_frac)
        pnl_bnb -= GAS_BNB  # sell tx gas
        remaining_frac -= our_chunk_frac
        n_sells += 1

    # If D never fully exited, timeout-exit remainder at last seen mcap
    if remaining_frac > 1e-6:
        if last_event_mcap and last_event_mcap > 0:
            pnl_bnb += pnl_partial(entry_mcap, last_event_mcap, remaining_frac)
            pnl_bnb -= GAS_BNB  # final timeout-sell gas
            reason = "timeout_partial" if n_sells > 0 else "timeout_no_d_sell"
        else:
            reason = "no_exit_mcap"
    else:
        reason = "full_d_exit"

    return pnl_bnb, n_sells, remaining_frac, reason


def main():
    c = get_client()
    c.command("SET max_memory_usage=15000000000")

    print(f"Loading D's qualifying buys (≥ ${MIN_KOL_USD})…")
    t0 = time.time()
    d_buys = c.query(f"""
        SELECT token_addr, block, log_index,
               toFloat64(quote_in)/1e18 AS qi_bnb,
               toFloat64(tokens_out) AS to_amt
        FROM token_buyers
        WHERE buyer='{D_WALLET}' AND is_buy=1
          AND toFloat64(quote_in)/1e18 >= {MIN_KOL_BNB}
        ORDER BY token_addr, block, log_index
    """).result_rows
    print(f"  {len(d_buys):,} D buys ≥ ${MIN_KOL_USD} ({time.time()-t0:.1f}s)")

    tokens = sorted({r[0] for r in d_buys})
    print(f"  {len(tokens):,} unique D-tokens")

    # Pull D's ALL events (buys + sells) per token + market events
    print("Pulling per-token events…")
    t1 = time.time()
    BATCH = 1500
    d_events_by_tok = defaultdict(list)         # all D events
    market_events_by_tok = defaultdict(list)    # ALL events (any buyer) for mcap lookup
    for i in range(0, len(tokens), BATCH):
        batch = tokens[i:i+BATCH]
        toks = "','".join(batch)
        rows = c.query(f"""
            SELECT token_addr, block, log_index, is_buy,
                   toFloat64(quote_in) AS qi_wei,
                   toFloat64(tokens_out) AS to_amt,
                   buyer
            FROM token_buyers
            WHERE token_addr IN ('{toks}')
            ORDER BY token_addr, block, log_index
        """).result_rows
        for r in rows:
            tok, blk, li, ib, qiw, toa, buyer = r
            market_events_by_tok[tok].append((blk, ib, qiw, toa, buyer))
            if (buyer or "").lower() == D_WALLET:
                d_events_by_tok[tok].append((blk, ib, qiw, toa))
        print(f"  batch {i//BATCH+1}/{(len(tokens)-1)//BATCH+1}", flush=True)
    print(f"  events loaded ({time.time()-t1:.1f}s)")

    # Pull token names
    print("Pulling token names…")
    names = {}
    for i in range(0, len(tokens), BATCH):
        batch = tokens[i:i+BATCH]
        toks = "','".join(batch)
        nr = c.query(f"""
            SELECT token_addr, name, symbol FROM token_metadata
            WHERE token_addr IN ('{toks}')
        """).result_rows
        for r in nr:
            names[r[0]] = (
                (r[1] or "").replace("\n"," ").replace("\r"," ").replace(",", ";"),
                (r[2] or "").replace("\n"," ").replace("\r"," ").replace(",", ";"),
            )

    print(f"Simulating {len(d_buys):,} copy trades with mirror-sells…")
    t2 = time.time()
    records = []
    skipped = 0
    for tok, buy_blk, buy_li, buy_qi_bnb, buy_to_amt in d_buys:
        market_evs = market_events_by_tok.get(tok, [])
        d_evs = d_events_by_tok.get(tok, [])
        if not market_evs:
            skipped += 1; continue

        # Find +1 block mcap (first event after buy_blk)
        plus1_mcap = None
        plus1_blk = None
        for er in market_evs:
            blk, ib, qiw, toa, _by = er
            if blk > buy_blk:
                m = mcap(qiw, toa)
                if m > 0 and not (m > 1e12 and qiw < 1e15):
                    plus1_mcap = m
                    plus1_blk = blk
                    break
        if plus1_mcap is None or plus1_blk is None:
            skipped += 1; continue

        # Build D's running token balance + sell ratios (post our entry)
        # Track D's balance up to and including buy_blk (so balance at our entry)
        d_running_to = 0.0
        for d_blk, d_ib, d_qiw, d_toa in d_evs:
            if d_blk > buy_blk:
                break
            if d_ib:
                d_running_to += float(d_toa or 0)
            else:
                d_running_to -= float(d_toa or 0)
        # Now d_running_to is D's balance at the time of OUR entry.
        # Walk forward: D's events AFTER our entry; record sells with ratios.
        d_pos = d_running_to
        d_sells_after_entry = []  # (sell_blk, ratio_of_d_position, sell_block_mcap)
        for d_blk, d_ib, d_qiw, d_toa in d_evs:
            if d_blk <= buy_blk:
                continue
            if d_blk > plus1_blk + MAX_HOLD_BLK:
                break
            tokens_amt = float(d_toa or 0)
            if d_ib:
                d_pos += tokens_amt
            else:
                if d_pos <= 0:
                    continue
                ratio = min(1.0, tokens_amt / d_pos)
                d_sells_after_entry.append((d_blk, ratio, mcap(d_qiw, d_toa)))
                d_pos -= tokens_amt
                if d_pos < 0:
                    d_pos = 0

        # Build event slice AFTER our entry for mcap lookups (limit window)
        entry_evs_after = []
        last_mcap_in_window = plus1_mcap
        for er in market_evs:
            blk, ib, qiw, toa, _by = er
            if blk < plus1_blk:
                continue
            if blk > plus1_blk + MAX_HOLD_BLK:
                break
            m = mcap(qiw, toa)
            if m > 0 and not (m > 1e12 and qiw < 1e15):
                last_mcap_in_window = m
            entry_evs_after.append(er)

        # Simulate at delay=1 and delay=2
        pnl_1, n_sells_1, rem_1, reason_1 = simulate_trade(
            entry_evs_after, d_sells_after_entry, plus1_mcap, last_mcap_in_window, 1
        )
        pnl_2, n_sells_2, rem_2, reason_2 = simulate_trade(
            entry_evs_after, d_sells_after_entry, plus1_mcap, last_mcap_in_window, 2
        )

        nm, sym = names.get(tok, ("", ""))
        records.append({
            "token_addr": tok,
            "token_name": nm[:40],
            "token_symbol": sym[:14],
            "d_buy_block": buy_blk,
            "d_buy_bnb": round(buy_qi_bnb, 4),
            "d_buy_usd": round(buy_qi_bnb * BNB_USD, 2),
            "d_entry_mcap": round(mcap(buy_qi_bnb * 1e18, buy_to_amt), 2),
            "our_entry_mcap": round(plus1_mcap, 2),
            "slip_plus1_pct": round((plus1_mcap / max(1, mcap(buy_qi_bnb * 1e18, buy_to_amt)) - 1) * 100, 2),
            "n_d_sells_after_entry": len(d_sells_after_entry),
            "pnl_d1_usd": round(pnl_1 * BNB_USD, 2),
            "n_our_sells_d1": n_sells_1,
            "rem_pct_d1": round(rem_1 * 100, 1),
            "reason_d1": reason_1,
            "pnl_d2_usd": round(pnl_2 * BNB_USD, 2),
            "n_our_sells_d2": n_sells_2,
            "reason_d2": reason_2,
        })

    print(f"  done ({time.time()-t2:.1f}s); {len(records):,} simulated, {skipped:,} skipped")

    # ─── Write CSV ──────────────────────────────────────────────────────
    fields = ["row","token_name","token_symbol","token_addr","d_buy_block",
              "d_buy_bnb","d_buy_usd","d_entry_mcap","our_entry_mcap","slip_plus1_pct",
              "n_d_sells_after_entry",
              "pnl_d1_usd","n_our_sells_d1","rem_pct_d1","reason_d1",
              "pnl_d2_usd","n_our_sells_d2","reason_d2"]
    with open(OUT_CSV, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for i, r in enumerate(records, 1):
            r["row"] = i
            w.writerow(r)
    print(f"CSV: {OUT_CSV} ({OUT_CSV.stat().st_size//1024:,} KB)")

    # ─── Aggregate ──────────────────────────────────────────────────────
    n = len(records)
    if n == 0:
        print("No records!"); return
    total_d1 = sum(r["pnl_d1_usd"] for r in records)
    total_d2 = sum(r["pnl_d2_usd"] for r in records)
    wins_d1 = sum(1 for r in records if r["pnl_d1_usd"] > 0)
    wins_d2 = sum(1 for r in records if r["pnl_d2_usd"] > 0)

    # By exit reason
    reason_groups = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    for r in records:
        s = reason_groups[r["reason_d1"]]
        s["n"] += 1
        s["pnl"] += r["pnl_d1_usd"]

    # By entry mcap bucket
    buckets = [("<5k",0,5000),("5k-10k",5000,10000),("10k-20k",10000,20000),
               ("20k-50k",20000,50000),("50k+",50000,1e15)]
    by_bkt = defaultdict(lambda: {"n":0,"pnl_d1":0.0,"pnl_d2":0.0,"wins":0})
    for r in records:
        em = r["our_entry_mcap"]
        for name, lo, hi in buckets:
            if lo <= em < hi:
                s = by_bkt[name]
                s["n"] += 1
                s["pnl_d1"] += r["pnl_d1_usd"]
                s["pnl_d2"] += r["pnl_d2_usd"]
                if r["pnl_d1_usd"] > 0: s["wins"] += 1
                break

    # Span from blocks
    blocks_used = [r["d_buy_block"] for r in records]
    span_days = max(1, int((max(blocks_used) - min(blocks_used)) * 0.45 / 86400))

    md = ["# D copy-trade with mirror-D-sells (2026-05-12)\n"]
    md.append(f"Setup:")
    md.append(f"- Copy D's BUY at +1 block; only buys ≥ ${MIN_KOL_USD}")
    md.append(f"- Position: {SIZE_BNB} BNB · 1% fee/side · size-aware slip")
    md.append(f"- Gas: ${GAS_BNB*BNB_USD:.2f} per tx (entry + each sell)")
    md.append(f"- Mirror D's sell ratio at +1 or +2 blocks after each D sell")
    md.append(f"- Timeout: {MAX_HOLD_BLK} blocks (~{MAX_HOLD_BLK*0.45/60:.1f}min) — force-exit remainder at last mcap\n")
    md.append(f"Sample: **{n:,} trades** over **{span_days} days** "
              f"(block {min(blocks_used):,} → {max(blocks_used):,})\n")

    md.append("## Headline\n")
    md.append("| Sell delay | Total | $/trade | Win % | $/day |")
    md.append("|---|---|---|---|---|")
    md.append(f"| **+1 block** | ${total_d1:+,.0f} | ${total_d1/n:+.2f} | "
              f"{100*wins_d1/n:.1f}% | **${total_d1/span_days:+.2f}** |")
    md.append(f"| **+2 block** | ${total_d2:+,.0f} | ${total_d2/n:+.2f} | "
              f"{100*wins_d2/n:.1f}% | **${total_d2/span_days:+.2f}** |")
    md.append("")

    md.append("## By entry mcap bucket (+1 block sell delay)\n")
    md.append("| Bucket | Trades | $/trade @d1 | $/trade @d2 | Win % @d1 | Total @d1 | $/day @d1 |")
    md.append("|---|---|---|---|---|---|---|")
    for bname,_,_ in buckets:
        s = by_bkt.get(bname)
        if not s or s["n"] == 0: continue
        pt1 = s["pnl_d1"]/s["n"]
        pt2 = s["pnl_d2"]/s["n"]
        emo = "**" if pt1 > 0 else ""
        md.append(f"| {bname} | {s['n']:,} | {emo}${pt1:+.2f}{emo} | ${pt2:+.2f} "
                  f"| {100*s['wins']/s['n']:.1f}% | ${s['pnl_d1']:+,.0f} | "
                  f"{emo}${s['pnl_d1']/span_days:+.2f}{emo} |")
    md.append("")

    md.append("## By exit reason (+1 block sell delay)\n")
    md.append("| Reason | Trades | $/trade | Total |")
    md.append("|---|---|---|---|")
    for reason in sorted(reason_groups.keys(), key=lambda k: -reason_groups[k]["pnl"]):
        s = reason_groups[reason]
        if s["n"] == 0: continue
        md.append(f"| {reason} | {s['n']:,} | ${s['pnl']/s['n']:+.2f} | ${s['pnl']:+,.0f} |")
    md.append("")

    # D sell distribution
    n_no_sells = sum(1 for r in records if r["n_d_sells_after_entry"] == 0)
    n_1_sell = sum(1 for r in records if r["n_d_sells_after_entry"] == 1)
    n_2plus = sum(1 for r in records if r["n_d_sells_after_entry"] >= 2)
    md.append("## How often D sells (after our entry)\n")
    md.append(f"- 0 sells from D: **{n_no_sells:,}** ({100*n_no_sells/n:.1f}%) — timeout exits")
    md.append(f"- 1 sell: {n_1_sell:,} ({100*n_1_sell/n:.1f}%)")
    md.append(f"- 2+ sells: {n_2plus:,} ({100*n_2plus/n:.1f}%)")
    md.append("")

    # Best individual trades
    sorted_records = sorted(records, key=lambda r: -r["pnl_d1_usd"])
    md.append("## Top 10 winners (+1 block sell delay)\n")
    md.append("| token | name | D buy $ | entry mcap | n sells | PnL |")
    md.append("|---|---|---|---|---|---|")
    for r in sorted_records[:10]:
        md.append(f"| `{r['token_addr'][:14]}…` | {r['token_name']} | "
                  f"${r['d_buy_usd']:.0f} | ${r['our_entry_mcap']:,.0f} | "
                  f"{r['n_d_sells_after_entry']} | **${r['pnl_d1_usd']:+,.2f}** |")
    md.append("")

    md.append("## Bottom 10 losers (+1 block sell delay)\n")
    md.append("| token | name | D buy $ | entry mcap | n sells | PnL |")
    md.append("|---|---|---|---|---|---|")
    for r in sorted_records[-10:]:
        md.append(f"| `{r['token_addr'][:14]}…` | {r['token_name']} | "
                  f"${r['d_buy_usd']:.0f} | ${r['our_entry_mcap']:,.0f} | "
                  f"{r['n_d_sells_after_entry']} | ${r['pnl_d1_usd']:+,.2f} |")
    md.append("")

    OUT_MD.write_text("\n".join(md))
    print(f"Markdown: {OUT_MD}")
    print("\n" + "=" * 78)
    print(f"  {n:,} D-copy trades over {span_days} days")
    print(f"  Sell delay +1blk: total ${total_d1:+,.0f}  $/trade ${total_d1/n:+.2f}  "
          f"win% {100*wins_d1/n:.1f}%  $/day ${total_d1/span_days:+.2f}")
    print(f"  Sell delay +2blk: total ${total_d2:+,.0f}  $/trade ${total_d2/n:+.2f}  "
          f"win% {100*wins_d2/n:.1f}%  $/day ${total_d2/span_days:+.2f}")
    print("=" * 78)


if __name__ == "__main__":
    main()
