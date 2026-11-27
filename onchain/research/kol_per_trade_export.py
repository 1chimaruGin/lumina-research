"""
kol_per_trade_export.py — every KOL buy event with +1 block copy outcome.

For each named KOL (A-O, 15 wallets), pull every BUY event where:
  - KOL paid >= $400 in BNB (filter spam-small buys after a big one)

Then compute "what would we earn copying at +1 block":
  - entry_mcap = mcap at the FIRST event AFTER KOL's buy block (i.e. block+1)
  - Simulate two exit policies on a 0.03 BNB copy:
      PnL@10: only start checking SL/TP after block+10 from entry
              (skip first 10 blocks of noise)
              TP = +20% mcap, SL = -10% mcap, hard timeout at +200 blocks
      PnL@20: same but check window starts at entry+20
  - PnL is realized USD on 0.03 BNB position, 1% fee/side, slip, gas

Output: research/2026-05-03_kol_per_trade.csv
Columns:
  row, date_jst, kol_name, token_name, token_addr,
  kol_buy_bnb, kol_buy_usd, kol_entry_mcap, entry_plus1_mcap,
  pnl_10_usd, exit_10_reason, pnl_20_usd, exit_20_reason
"""
import csv, sys, time
from pathlib import Path
from collections import defaultdict
from datetime import timezone, timedelta

sys.path.insert(0, "/home/kyi/LuminaV2/onchain/launchpad-snipe/tools")
from db import get_client

BNB_USD       = 640.0
SIZE_BNB      = 0.03
FEE_PER_SIDE  = 0.01
GAS_BNB       = 0.00056          # 1 gwei × 280k × 2 tx
TOTAL_SUPPLY  = 1_000_000_000
MIN_KOL_USD   = 400.0
MAX_HOLD_BLK  = 200
TP_PCT        = 0.20
SL_PCT        = 0.10
JST           = timezone(timedelta(hours=9))

OUT_CSV = Path("/home/kyi/LuminaV2/onchain/research/2026-05-03_kol_per_trade.csv")
OUT_SUMMARY = Path("/home/kyi/LuminaV2/onchain/research/2026-05-03_kol_per_trade_summary.md")

KOL_WALLETS = {
    "0xbf004bff64725914ee36d03b87d6965b0ced4903": "A",
    "0xfe631cd3c9f7e879f936515265302677805f87b9": "B",
    "0x7a2363a401b2340c7941dd2eeff0196a5078d2e6": "C",
    "0x2ce9d43d1cba6ae31d7f07bfe0098dfa2d833373": "D",
    "0x085111103c78e708199e1779789eefe9529d5d3a": "E",
    "0x176e6378b7c9010f0456bee76ce3039d36dc37c8": "F",
    "0x7e8fb0392542812476d9f2d0d71c01d1fa0776c5": "G",
    "0xa7d4ffc4eca3c71af150ce302560a9d04a1d2b9f": "H",
    "0x077b9981bc8a2ca417cea41861111da63266988b": "I",
    "0x8d5624fa29526c879a1ca7560961e4c5a08089ae": "J",
    "0xa05ec35f7d1eba823cff2ed26aeaed419683742f": "K",
    "0x0cfba30f815e6209bb60480236dad04e00e5c7c9": "L",
    "0xc2c6acd377458010713e733e1b21dd6f670d091c": "M",
    "0x76a280376c5332abbbae1786a73c70116906e757": "N",
    "0x38e47fece3ea323e864c65410f6458c820eaa897": "O",
}
KOL_SET = set(KOL_WALLETS.keys())
MIN_KOL_BNB = MIN_KOL_USD / BNB_USD  # 0.625 BNB at $640


def mcap(qi_wei, to_wei):
    if not to_wei or to_wei == 0:
        return 0
    return (float(qi_wei) / float(to_wei)) * TOTAL_SUPPLY * BNB_USD


def slip(size_bnb, mcap_usd):
    if mcap_usd <= 0:
        return 0.5
    pool_bnb = mcap_usd / BNB_USD
    return min(0.5, size_bnb / pool_bnb)


def pnl_copy_trade(em, ex):
    """Realized USD P&L on a 0.03 BNB copy trade, with realistic costs."""
    if em <= 0 or ex <= 0:
        return 0.0
    si = slip(SIZE_BNB, em)
    so = slip(SIZE_BNB, ex)
    g = ex / em
    net_ratio = g * (1 - FEE_PER_SIDE - si) * (1 - FEE_PER_SIDE - so)
    pnl_bnb = SIZE_BNB * net_ratio - SIZE_BNB - GAS_BNB
    return pnl_bnb * BNB_USD


def simulate_exit(events_after_entry, entry_mcap, skip_blocks):
    """
    events_after_entry: list of (block_offset_from_entry, qi_wei, to_wei)
                       Each event AFTER our +1 block entry.
    skip_blocks: only START checking SL/TP after this many blocks elapsed
    Returns: (pnl_usd, exit_reason, exit_mcap)
    """
    if entry_mcap <= 0:
        return (0.0, "bad_entry", 0.0)

    sl_thresh = entry_mcap * (1 - SL_PCT)
    tp_thresh = entry_mcap * (1 + TP_PCT)
    last_mcap = entry_mcap

    for offset, qi, to in events_after_entry:
        m = mcap(qi, to)
        if m <= 0:
            continue
        # Dust spike guard: ignore mcap moves caused by 0-BNB dust events
        if m > entry_mcap * 50 and qi < 1e15:
            continue
        last_mcap = m
        if offset > MAX_HOLD_BLK:
            return (pnl_copy_trade(entry_mcap, m), "timeout", m)
        if offset < skip_blocks:
            continue  # noise window, do not act
        if m <= sl_thresh:
            return (pnl_copy_trade(entry_mcap, m), "sl", m)
        if m >= tp_thresh:
            return (pnl_copy_trade(entry_mcap, tp_thresh), "tp", tp_thresh)

    return (pnl_copy_trade(entry_mcap, last_mcap), "end_of_data", last_mcap)


def main():
    c = get_client()
    c.command("SET max_memory_usage=15000000000")

    # Step 1: pull all KOL buy events ≥ $400 (with date)
    print(f"Loading KOL buys (size ≥ {MIN_KOL_BNB:.3f} BNB / ${MIN_KOL_USD})…")
    t0 = time.time()
    kol_list_sql = "','".join(KOL_SET)
    kol_buys = c.query(f"""
        SELECT b.token_addr, b.buyer, b.block, b.log_index, b.tx_hash,
               toFloat64(b.quote_in)/1e18 AS qi_bnb,
               toFloat64(b.tokens_out) AS to_amt,
               t.create_ts
        FROM token_buyers b
        LEFT JOIN tokens t ON t.token_addr = b.token_addr
        WHERE b.buyer IN ('{kol_list_sql}')
          AND b.is_buy = 1
          AND toFloat64(b.quote_in)/1e18 >= {MIN_KOL_BNB}
        ORDER BY b.token_addr, b.block, b.log_index
    """).result_rows
    print(f"  {len(kol_buys):,} qualifying KOL buys ({time.time()-t0:.1f}s)")

    # Step 2: pull events for those tokens (events from KOL buy block .. +220)
    # We need entry+1 mcap, then events in +10 / +20 windows up to +200.
    print("Pulling event windows around each KOL buy…")
    tokens_needed = sorted({r[0] for r in kol_buys})
    print(f"  {len(tokens_needed):,} unique tokens to query")

    BATCH = 1500
    events_by_token = defaultdict(list)
    t1 = time.time()
    for i in range(0, len(tokens_needed), BATCH):
        batch = tokens_needed[i:i+BATCH]
        toks = "','".join(batch)
        ev_rows = c.query(f"""
            SELECT token_addr, block, log_index, is_buy,
                   toFloat64(quote_in)/1e18 AS qi_bnb,
                   toFloat64(quote_in) AS qi_wei,
                   toFloat64(tokens_out) AS to_amt
            FROM token_buyers
            WHERE token_addr IN ('{toks}')
            ORDER BY token_addr, block, log_index
        """).result_rows
        for er in ev_rows:
            events_by_token[er[0]].append(er)
        if (i // BATCH) % 5 == 0:
            print(f"  batch {i//BATCH+1}/{(len(tokens_needed)-1)//BATCH+1}", flush=True)
    print(f"  events loaded ({time.time()-t1:.1f}s)")

    # Step 3: pull token names (batched — IN clause hits max_query_size if too large)
    print("Pulling token names…")
    names = {}
    for i in range(0, len(tokens_needed), BATCH):
        batch = tokens_needed[i:i+BATCH]
        toks = "','".join(batch)
        name_rows = c.query(f"""
            SELECT token_addr, name, symbol FROM token_metadata
            WHERE token_addr IN ('{toks}')
        """).result_rows
        for r in name_rows:
            names[r[0]] = (
                (r[1] or "").replace("\n", " ").replace("\r", " ").replace(",", ";"),
                (r[2] or "").replace("\n", " ").replace("\r", " ").replace(",", ";"),
            )
    print(f"  {len(names):,} names loaded")

    # Step 4: per-KOL-buy simulation
    print("Simulating per-trade copy outcomes…")
    records = []
    for kb in kol_buys:
        token, buyer, blk, li, txh, qi_bnb, to_amt, create_ts = kb
        kol_name = KOL_WALLETS.get((buyer or "").lower(), "?")

        kol_entry_mcap = mcap(qi_bnb * 1e18, to_amt)
        if kol_entry_mcap <= 0:
            continue

        evs = events_by_token.get(token, [])
        # find +1 block entry (first event after kol's block)
        plus1 = None
        events_after_entry = []  # offsets from "our entry block" (KOL block + 1)
        our_entry_block = blk + 1
        for er in evs:
            _, e_blk, e_li, e_is_buy, e_qi_bnb, e_qi_wei, e_to_amt = er
            if e_blk <= blk:
                continue
            # find +1 block: first event at block > kol_blk
            if plus1 is None:
                plus1 = (e_blk, e_qi_wei, e_to_amt)
                our_entry_block = e_blk  # use actual entry block (may be > kol+1 if events are sparse)
                continue
            # events AFTER our entry
            offset = e_blk - our_entry_block
            if offset > MAX_HOLD_BLK + 5:
                break
            events_after_entry.append((offset, e_qi_wei, e_to_amt))

        if plus1 is None:
            continue  # no event after kol's buy — can't copy

        entry_mcap = mcap(plus1[1], plus1[2])
        if entry_mcap <= 0:
            continue

        pnl10, reason10, ex10 = simulate_exit(events_after_entry, entry_mcap, skip_blocks=10)
        pnl20, reason20, ex20 = simulate_exit(events_after_entry, entry_mcap, skip_blocks=20)

        date_jst = ""
        if create_ts:
            try:
                date_jst = create_ts.astimezone(JST).strftime("%Y-%m-%d %H:%M")
            except Exception:
                date_jst = str(create_ts)[:16]

        n, s = names.get(token, ("", ""))
        records.append({
            "date_jst": date_jst,
            "kol_name": kol_name,
            "token_name": n[:40],
            "token_symbol": s[:14],
            "token_addr": token,
            "kol_buy_bnb": round(qi_bnb, 4),
            "kol_buy_usd": round(qi_bnb * BNB_USD, 2),
            "kol_entry_mcap": round(kol_entry_mcap, 2),
            "entry_plus1_mcap": round(entry_mcap, 2),
            "plus1_slip_pct": round((entry_mcap / kol_entry_mcap - 1) * 100, 2),
            "pnl_10_usd": round(pnl10, 2),
            "exit_10_reason": reason10,
            "exit_10_mcap": round(ex10, 2),
            "pnl_20_usd": round(pnl20, 2),
            "exit_20_reason": reason20,
            "exit_20_mcap": round(ex20, 2),
        })

    print(f"  {len(records):,} copy-able trades simulated")

    # Sort by date
    records.sort(key=lambda r: r["date_jst"])

    # Write CSV
    fields = ["row","date_jst","kol_name","token_name","token_symbol","token_addr",
              "kol_buy_bnb","kol_buy_usd","kol_entry_mcap","entry_plus1_mcap",
              "plus1_slip_pct","pnl_10_usd","exit_10_reason","exit_10_mcap",
              "pnl_20_usd","exit_20_reason","exit_20_mcap"]
    with open(OUT_CSV, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for i, r in enumerate(records, 1):
            r["row"] = i
            w.writerow(r)
    print(f"\nCSV: {OUT_CSV} ({OUT_CSV.stat().st_size//1024:,} KB)")

    # ── Summary by KOL ─────────────────────────────────────────────────
    md = ["# KOL per-trade copy outcomes (2026-05-03)\n"]
    md.append(f"Setup:")
    md.append(f"- Copy at +1 block after each named KOL's BUY event")
    md.append(f"- Filter: KOL buy size ≥ ${MIN_KOL_USD} (drops small spam-after-big)")
    md.append(f"- Our position: {SIZE_BNB} BNB · 1% fee/side · size-aware slip · 1 gwei gas")
    md.append(f"- TP=+20%, SL=-10%, max hold = {MAX_HOLD_BLK} blocks (~{MAX_HOLD_BLK*0.45:.0f}s)")
    md.append(f"- PnL@10: check SL/TP only after entry+10 blocks (noise filter)")
    md.append(f"- PnL@20: same but skip 20 blocks of noise")
    md.append("")
    md.append(f"Sample: **{len(records):,} qualifying KOL buys** across 15 named wallets.\n")
    md.append("## Summary by KOL\n")
    md.append("| KOL | Trades | $/trade @10 | total @10 | win % @10 | $/trade @20 | total @20 | win % @20 |")
    md.append("|---|---|---|---|---|---|---|---|")

    by_kol = defaultdict(list)
    for r in records:
        by_kol[r["kol_name"]].append(r)

    for kn in sorted(by_kol.keys()):
        rs = by_kol[kn]
        n = len(rs)
        if n == 0: continue
        pnl10 = sum(r["pnl_10_usd"] for r in rs)
        pnl20 = sum(r["pnl_20_usd"] for r in rs)
        win10 = sum(1 for r in rs if r["pnl_10_usd"] > 0)
        win20 = sum(1 for r in rs if r["pnl_20_usd"] > 0)
        md.append(f"| {kn} | {n:,} | ${pnl10/n:+.2f} | ${pnl10:+,.0f} | {100*win10/n:.1f}% | "
                  f"${pnl20/n:+.2f} | ${pnl20:+,.0f} | {100*win20/n:.1f}% |")

    md.append("")
    total10 = sum(r["pnl_10_usd"] for r in records)
    total20 = sum(r["pnl_20_usd"] for r in records)
    win10 = sum(1 for r in records if r["pnl_10_usd"] > 0)
    win20 = sum(1 for r in records if r["pnl_20_usd"] > 0)
    md.append(f"**Grand total (all KOLs):**")
    md.append(f"- PnL @10: ${total10:+,.0f} · ${total10/max(1,len(records)):+.2f}/trade · "
              f"{100*win10/max(1,len(records)):.1f}% win")
    md.append(f"- PnL @20: ${total20:+,.0f} · ${total20/max(1,len(records)):+.2f}/trade · "
              f"{100*win20/max(1,len(records)):.1f}% win")
    md.append("")
    md.append(f"Data window covers {records[0]['date_jst']} to {records[-1]['date_jst']}.")

    # Days span
    try:
        from datetime import datetime
        d0 = datetime.strptime(records[0]['date_jst'], "%Y-%m-%d %H:%M")
        d1 = datetime.strptime(records[-1]['date_jst'], "%Y-%m-%d %H:%M")
        days = max(1, (d1 - d0).days)
        md.append(f"Span: {days} days → **${total10/days:+.2f}/day @10**, **${total20/days:+.2f}/day @20**")
    except Exception:
        pass

    md.append("\nSee raw rows in CSV.")
    OUT_SUMMARY.write_text("\n".join(md))
    print(f"Summary: {OUT_SUMMARY}")

    # Echo to stdout
    print("\n" + "=" * 80)
    print(f"  Total trades: {len(records):,}")
    print(f"  @10: total=${total10:+,.0f}  $/trade=${total10/max(1,len(records)):+.2f}  "
          f"win%={100*win10/max(1,len(records)):.1f}%")
    print(f"  @20: total=${total20:+,.0f}  $/trade=${total20/max(1,len(records)):+.2f}  "
          f"win%={100*win20/max(1,len(records)):.1f}%")
    print("=" * 80)


if __name__ == "__main__":
    main()
