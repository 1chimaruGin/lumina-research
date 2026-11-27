"""
dclone_per_token_export.py — re-run DCLONE_V1 backtest and save per-token detail.

Same filter + exit logic as backtest_dclone.py with the validated DCLONE_V1 config:
  - Filter: tier IN ('B_proven','C_active') AND curated_kols_b10 >= 5
  - Entry: first event >= block 10
  - Exit:  SL=70%, TP=10×, hold=100 blocks (no trail)
  - Size:  0.03 BNB, 1 gwei gas

Outputs:
  dclone-snipe/data/dclone_v1_per_token.csv      machine-readable
  dclone-snipe/data/dclone_v1_per_token.txt      human-readable

Per-trade columns:
  rank, token, name, symbol, dev, launch_block, entry_block, entry_mcap_usd,
  exit_reason, exit_mcap_usd, ladder_legs, pnl_usd, pnl_bnb, migrated,
  curated_kols_b10, holders_b30, token_total_bnb, n_unique_buyers,
  age_at_entry_secs
"""
import argparse, csv, os, sys, time
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "launchpad-snipe" / "tools"))
from db import get_client

ROOT = Path("/home/kyi/LuminaV2/onchain/dclone-snipe")
OUT = ROOT / "data"
OUT.mkdir(parents=True, exist_ok=True)

BNB_USD = 640.0
SIZE_BNB = 0.03
FEE = 0.01
GAS = 0.00056
TOTAL_SUPPLY = 1_000_000_000


def slip(s, m): return min(0.5, s/(m/BNB_USD)) if m > 0 else 0.5


def pnl_partial(em, ex, sz):
    if em <= 0 or ex is None: return 0
    si = slip(sz, em); so = slip(sz, ex)
    g = ex/em
    return (sz*g*(1-FEE-si)*(1-FEE-so) - sz) * BNB_USD


def mcap_from(qi, to):
    if not to or to == 0: return 0
    return (qi/to) * TOTAL_SUPPLY * BNB_USD


def simulate(events, entry_block_offset, hold_blocks, sl_pct, tp_ladder,
             trail_pct, trail_arm):
    """Returns dict with: entry_event, entry_mcap, exit_mcap, exit_reason, ladder_legs, pnl_usd"""
    entry_event = None
    for ev in events:
        if ev[0] >= entry_block_offset:
            entry_event = ev
            break
    if entry_event is None:
        return {"reason": "no_entry"}
    em = mcap_from(entry_event[2], entry_event[3])
    if em <= 0 or em < 500 or em > 50_000:
        return {"reason": "bad_em", "entry_mcap": em}

    rmax = em
    last_mcap = em
    sl_thresh = em * (1 - sl_pct)
    arm_thresh = em * trail_arm
    ladder = sorted(tp_ladder, key=lambda x: x[0])
    ladder_idx = 0
    legs_filled = []
    remaining_frac = 1.0

    exit_mcap = None
    reason = None

    for blk_off, is_buy, qi, to in events:
        if blk_off <= entry_event[0]: continue
        if blk_off > entry_event[0] + hold_blocks:
            exit_mcap = last_mcap
            reason = "timeout"
            break
        m = mcap_from(qi, to)
        if m <= 0: continue
        if m > em*50 and qi < 1e15: continue
        last_mcap = m
        if m > rmax: rmax = m
        if m <= sl_thresh:
            exit_mcap = m; reason = "sl"; break
        # TP ladder
        while ladder_idx < len(ladder) and m >= em * ladder[ladder_idx][0]:
            target_x, frac = ladder[ladder_idx]
            sell_frac = min(frac, remaining_frac)
            if sell_frac > 0:
                legs_filled.append({"target_x": target_x, "frac": sell_frac, "mcap": em*target_x})
                remaining_frac -= sell_frac
            ladder_idx += 1
            if remaining_frac <= 0:
                exit_mcap = em * target_x
                reason = "tp_full_ladder"
                break
        if reason: break
        if rmax >= arm_thresh and m <= rmax * (1 - trail_pct):
            exit_mcap = m; reason = "trail"; break

    if exit_mcap is None:
        exit_mcap = last_mcap
        reason = "end"

    # Compute total pnl
    pnl_usd = 0.0
    for leg in legs_filled:
        pnl_usd += pnl_partial(em, leg["mcap"], SIZE_BNB * leg["frac"])
    if remaining_frac > 0:
        pnl_usd += pnl_partial(em, exit_mcap, SIZE_BNB * remaining_frac)
    pnl_usd -= GAS * BNB_USD * (1 + len(legs_filled))

    return {
        "reason": reason,
        "entry_mcap": em,
        "exit_mcap": exit_mcap,
        "ladder_legs": legs_filled,
        "pnl_usd": pnl_usd,
        "remaining_frac": remaining_frac,
        "entry_block_off": entry_event[0],
        "peak_mcap": rmax,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--filter", default="(tier IN ('B_proven','C_active')) AND curated_kols_b10 >= 5")
    ap.add_argument("--entry-block", type=int, default=10)
    ap.add_argument("--hold-blocks", type=int, default=100)
    ap.add_argument("--sl", type=float, default=0.70)
    ap.add_argument("--tp-ladder", type=str, default="10.0:1.0")
    ap.add_argument("--trail", type=float, default=0.99)
    ap.add_argument("--trail-arm", type=float, default=100.0)
    ap.add_argument("--size", type=float, default=0.03)
    args = ap.parse_args()
    global SIZE_BNB
    SIZE_BNB = args.size

    ladder = [tuple(float(x) for x in p.split(":")) for p in args.tp_ladder.split(",")]

    c = get_client()
    c.command("SET max_memory_usage=15000000000")
    print(f"DCLONE_V1 backtest with per-token export")
    print(f"  filter:    {args.filter}")
    print(f"  entry:     block {args.entry_block}")
    print(f"  exit:      SL={args.sl*100:.0f}% TP={ladder} hold={args.hold_blocks}blk")
    print(f"  size:      {SIZE_BNB} BNB · gas ${GAS*BNB_USD:.2f}")
    print()

    print("Loading qualifying tokens with metadata…")
    rows = c.query(f"""
      SELECT f.token_addr, f.tier, f.curated_kols_b10, f.holders_b30,
             ts.dev_wallet, ts.first_block AS launch_block, ts.migrated,
             ts.bnb_in_total, ts.n_unique_buyers,
             tm.name, tm.symbol
      FROM lumina.features_mig f
      INNER JOIN lumina.token_summary ts ON f.token_addr = ts.token_addr
      LEFT JOIN lumina.token_metadata  tm ON f.token_addr = tm.token_addr
      WHERE {args.filter}
    """).result_rows
    print(f"  {len(rows):,} tokens match filter")

    token_meta = {}
    for r in rows:
        token_meta[r[0]] = {
            "tier": r[1], "curated_kols_b10": r[2] or 0,
            "holders_b30": r[3] or 0,
            "dev": (r[4] or "").lower(),
            "launch_block": int(r[5]) if r[5] else 0,
            "migrated": int(r[6] or 0),
            "token_total_bnb": float(r[7] or 0),
            "n_unique_buyers": int(r[8] or 0),
            "name": (r[9] or "").replace("\n", " ").replace("\r", " "),
            "symbol": (r[10] or "").replace("\n", " ").replace("\r", " "),
        }

    BATCH = 5000
    tokens_list = list(token_meta.keys())
    trade_records = []
    n_skipped = 0
    skip_reasons = defaultdict(int)
    t0 = time.time()

    print("Pulling events + simulating…")
    for i in range(0, len(tokens_list), BATCH):
        batch = tokens_list[i:i+BATCH]
        token_csv = "','".join(batch)
        ev_rows = c.query(f"""
            SELECT b.token_addr, b.block, b.is_buy, b.quote_in, b.tokens_out, em.first_block
            FROM lumina.token_buyers b
            INNER JOIN lumina.token_early_metrics em ON b.token_addr = em.token_addr
            WHERE b.token_addr IN ('{token_csv}')
            ORDER BY b.token_addr, b.block, b.log_index
        """).result_rows

        per_token = defaultdict(list)
        for r in ev_rows:
            tok, blk, is_buy, qi, to, first_blk = r
            offset = blk - first_blk
            if offset > args.hold_blocks + 50: continue
            per_token[tok].append((offset, is_buy, int(qi), int(to)))

        for tok, evs in per_token.items():
            evs.sort()
            res = simulate(evs, args.entry_block, args.hold_blocks,
                           args.sl, ladder, args.trail, args.trail_arm)
            if res["reason"] in ("no_entry", "bad_em"):
                n_skipped += 1
                skip_reasons[res["reason"]] += 1
                continue
            meta = token_meta[tok]
            entry_block = meta["launch_block"] + res["entry_block_off"]
            age_secs = res["entry_block_off"] * 0.45
            trade_records.append({
                "token": tok,
                "name": meta["name"],
                "symbol": meta["symbol"],
                "dev": meta["dev"],
                "tier": meta["tier"],
                "launch_block": meta["launch_block"],
                "entry_block": entry_block,
                "age_at_entry_secs": round(age_secs, 1),
                "entry_mcap_usd": round(res["entry_mcap"], 2),
                "exit_mcap_usd": round(res["exit_mcap"], 2) if res["exit_mcap"] else None,
                "exit_reason": res["reason"],
                "ladder_legs": "; ".join(
                    f"sell {leg['frac']*100:.0f}% @ ${leg['mcap']:.0f}"
                    for leg in res["ladder_legs"]
                ) or "-",
                "n_ladder_legs": len(res["ladder_legs"]),
                "remaining_frac": round(res["remaining_frac"], 2),
                "peak_mcap_usd": round(res["peak_mcap"], 2),
                "pnl_usd": round(res["pnl_usd"], 2),
                "pnl_bnb": round(res["pnl_usd"] / BNB_USD, 6),
                "migrated": meta["migrated"],
                "curated_kols_b10": meta["curated_kols_b10"],
                "holders_b30": meta["holders_b30"],
                "token_total_bnb": round(meta["token_total_bnb"], 2),
                "n_unique_buyers": meta["n_unique_buyers"],
            })

        elapsed = time.time() - t0
        if (i // BATCH) % 5 == 0 and i > 0:
            print(f"  processed {i+BATCH}/{len(tokens_list)}  trades={len(trade_records):,}  "
                  f"skipped={n_skipped}", flush=True)

    print(f"\nTotal: {len(trade_records):,} trades, {n_skipped:,} skipped ({dict(skip_reasons)})")

    # Sort by pnl desc for the txt output (most interesting first)
    trade_records.sort(key=lambda x: -x["pnl_usd"])

    # Save CSV
    out_csv = OUT / "dclone_v1_per_token.csv"
    fields = ["token","name","symbol","dev","tier","launch_block","entry_block",
              "age_at_entry_secs","entry_mcap_usd","exit_mcap_usd","exit_reason",
              "ladder_legs","n_ladder_legs","remaining_frac","peak_mcap_usd",
              "pnl_usd","pnl_bnb","migrated","curated_kols_b10","holders_b30",
              "token_total_bnb","n_unique_buyers"]
    with open(out_csv, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(trade_records)
    print(f"\n  CSV  → {out_csv}  ({out_csv.stat().st_size//1024:,} KB)")

    # Save TXT (human-readable, sorted by PnL)
    out_txt = OUT / "dclone_v1_per_token.txt"
    with open(out_txt, "w") as f:
        f.write(f"{'='*120}\n")
        f.write(f"DCLONE_V1 backtest — per-token results\n")
        f.write(f"Filter:  {args.filter}\n")
        f.write(f"Entry:   block {args.entry_block}\n")
        f.write(f"Exit:    SL={args.sl*100:.0f}% TP-ladder={args.tp_ladder} hold={args.hold_blocks}blk (~{args.hold_blocks*0.45:.0f}s)\n")
        f.write(f"Size:    {args.size} BNB  ·  gas $0.36/RT\n")
        f.write(f"Trades:  {len(trade_records):,}\n")
        total = sum(t["pnl_usd"] for t in trade_records)
        wins = sum(1 for t in trade_records if t["pnl_usd"] > 0)
        f.write(f"Total:   ${total:+,.2f}  ({wins:,} wins / {len(trade_records)-wins:,} losses, "
                f"{100*wins/len(trade_records):.1f}% win rate)\n")
        f.write(f"$/trade: ${total/len(trade_records):+.2f}\n")
        f.write(f"$/day:   ${total/487:+.2f}  (over 487-day window)\n")
        f.write(f"\nSorted by PnL (highest first). All amounts in USD unless noted.\n")
        f.write(f"{'='*120}\n\n")

        for i, t in enumerate(trade_records, 1):
            name_disp = t['name'][:30] if t['name'] else '-'
            sym_disp = t['symbol'][:14] if t['symbol'] else '-'
            f.write(f"#{i:>5}  {t['token']}\n")
            f.write(f"        Name:    {name_disp:<30}  Symbol: {sym_disp}\n")
            f.write(f"        Dev:     {t['dev'][:12]}…  Tier: {t['tier']}  KOLs_b10: {t['curated_kols_b10']}  "
                    f"Holders_b30: {t['holders_b30']}\n")
            f.write(f"        Launch:  block {t['launch_block']:,}  Entry: block {t['entry_block']:,} "
                    f"({t['age_at_entry_secs']:.1f}s after launch)\n")
            f.write(f"        Entry mcap: ${t['entry_mcap_usd']:,.2f}\n")
            if t["n_ladder_legs"] > 0:
                f.write(f"        Ladder legs: {t['ladder_legs']}\n")
                if t["remaining_frac"] > 0:
                    f.write(f"        Remainder ({t['remaining_frac']*100:.0f}%) exit at: ${t['exit_mcap_usd']:,.2f}\n")
            else:
                f.write(f"        Exit mcap:  ${t['exit_mcap_usd']:,.2f}  ({t['exit_reason']})\n")
            f.write(f"        Peak mcap:  ${t['peak_mcap_usd']:,.2f}  (max during hold)\n")
            f.write(f"        PnL: ${t['pnl_usd']:+,.2f}  ({t['pnl_bnb']:+.6f} BNB)\n")
            f.write(f"        Migrated: {'YES' if t['migrated'] else 'no'}\n")
            f.write("\n")

    print(f"  TXT  → {out_txt}  ({out_txt.stat().st_size//1024:,} KB)")
    print(f"\nTotal records: {len(trade_records):,}")


if __name__ == "__main__":
    main()
