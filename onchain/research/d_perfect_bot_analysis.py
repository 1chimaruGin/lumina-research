"""
d_perfect_bot_analysis.py — playbook for a "trade like D" bot.

D's wallet: 0x2ce9d43d1cba6ae31d7f07bfe0098dfa2d833373

For each token D ever bought:
  total_bnb_paid  = sum of quote_in across D's BUY events
  total_bnb_recv  = sum of quote_in across D's SELL events
  pnl_bnb         = total_bnb_recv - total_bnb_paid   (negative if no sell yet)
  d_first_buy_blk = min(block) of D's buys
  d_last_sell_blk = max(block) of D's sells (or NULL)
  position_status = REALIZED (had sells) | OPEN (no sells)

Then per-token features for behaviour pattern:
  entry_offset (blocks), entry_mcap_usd, peak_mcap, exit_mcap,
  hold_blocks, dev_tier, prior_clean_kols, co_clean_kols, time-of-day.
"""
import csv, sys, time
from pathlib import Path
from collections import defaultdict, Counter
from statistics import median, mean, quantiles

sys.path.insert(0, "/home/kyi/LuminaV2/onchain/launchpad-snipe/tools")
from db import get_client

D = "0x2ce9d43d1cba6ae31d7f07bfe0098dfa2d833373"
BNB_USD = 640.0
TOTAL_SUPPLY = 1_000_000_000
OUT_DIR = Path("/home/kyi/LuminaV2/onchain/research")
OUT_CSV = OUT_DIR / "2026-05-03_d_perfect_bot.csv"
OUT_MD  = OUT_DIR / "2026-05-03_d_perfect_bot_findings.md"


def mcap_qiwei(qi_wei, to_wei):
    if not to_wei or to_wei == 0: return 0
    return (float(qi_wei) / float(to_wei)) * TOTAL_SUPPLY * BNB_USD


def main():
    c = get_client()
    c.command("SET max_memory_usage=15000000000")

    # Step 1 — D's per-token aggregated P&L from raw events
    print("Aggregating D's per-token P&L from token_buyers…")
    t0 = time.time()
    rows = c.query(f"""
        SELECT
            token_addr,
            sumIf(toFloat64(quote_in)/1e18, is_buy=1) AS total_bnb_paid,
            sumIf(toFloat64(quote_in)/1e18, is_buy=0) AS total_bnb_recv,
            countIf(is_buy=1) AS n_buys,
            countIf(is_buy=0) AS n_sells,
            minIf(block, is_buy=1) AS first_buy_blk,
            maxIf(block, is_buy=0) AS last_sell_blk,
            argMinIf(toFloat64(quote_in)/1e18, block, is_buy=1) AS first_buy_qi,
            argMinIf(toFloat64(tokens_out),    block, is_buy=1) AS first_buy_to
        FROM token_buyers
        WHERE buyer='{D}'
        GROUP BY token_addr
    """).result_rows
    print(f"  {len(rows):,} unique D-tokens ({time.time()-t0:.1f}s)")

    d_tokens = {}
    for r in rows:
        tok, paid, recv, nb, ns, fb_blk, ls_blk, fb_qi, fb_to = r
        d_tokens[tok] = {
            "token": tok,
            "paid_bnb": paid or 0,
            "recv_bnb": recv or 0,
            "pnl_bnb": (recv or 0) - (paid or 0),
            "n_buys": nb, "n_sells": ns,
            "first_buy_blk": fb_blk,
            "last_sell_blk": ls_blk,
            "first_buy_qi_bnb": fb_qi,
            "first_buy_to": fb_to,
            "status": "REALIZED" if ns > 0 else "OPEN",
        }

    # Step 2 — pull token metadata (left join, don't drop)
    print("Pulling token metadata + features…")
    t1 = time.time()
    tok_csv = "','".join(d_tokens.keys())
    meta_rows = c.query(f"""
        SELECT
            t.token_addr, t.dev_wallet, t.create_block, t.create_ts,
            f.tier, f.curated_kols_b10, f.holders_b10
        FROM tokens t
        LEFT JOIN features_mig f ON f.token_addr = t.token_addr
        WHERE t.token_addr IN ('{tok_csv}')
    """).result_rows
    for r in meta_rows:
        tok, dev, cb, ts, tier, ck, h = r
        if tok in d_tokens:
            d_tokens[tok].update({
                "dev_wallet": dev, "create_block": cb, "create_ts": ts,
                "tier": tier or "?", "curated_kols_b10": ck or 0,
                "holders_b10": h or 0,
            })
    print(f"  {sum(1 for v in d_tokens.values() if 'dev_wallet' in v):,} matched in tokens table "
          f"({time.time()-t1:.1f}s)")

    # Step 3 — pull events for entry mcap, peak, co-KOLs (only the ~220 blocks
    # around D's involvement). Use first_buy_blk - 30 .. last_sell_blk + 30.
    print("Pulling per-token event windows…")
    t2 = time.time()
    kol_rows = c.query("SELECT wallet FROM _kol_clean").result_rows
    kol_set = {r[0].lower() for r in kol_rows}

    BATCH = 2000
    tokens_list = list(d_tokens.keys())
    total = len(tokens_list)
    for i in range(0, total, BATCH):
        batch = tokens_list[i:i+BATCH]
        toks = "','".join(batch)
        ev_rows = c.query(f"""
            SELECT b.token_addr, b.block, b.is_buy, b.buyer,
                   b.quote_in, b.tokens_out
            FROM token_buyers b
            INNER JOIN tokens t ON t.token_addr = b.token_addr
            WHERE b.token_addr IN ('{toks}')
              AND b.block - t.create_block BETWEEN 0 AND 220
        """).result_rows

        per_tok_ev = defaultdict(list)
        for er in ev_rows:
            per_tok_ev[er[0]].append(er)

        for tok in batch:
            evs = per_tok_ev.get(tok, [])
            d_first_buy = d_tokens[tok]["first_buy_blk"]
            d_last_sell = d_tokens[tok].get("last_sell_blk")
            entry_mcap = 0
            peak_mcap = 0
            exit_mcap = None
            pre_kols = set()
            co_kols = set()
            n_pre_buyers = 0

            for er in evs:
                _, blk, is_buy, buyer, qi, to = er
                if not is_buy:
                    continue
                m = mcap_qiwei(qi, to)
                # entry mcap: D's first buy event
                if blk == d_first_buy and entry_mcap == 0:
                    entry_mcap = m
                # peak between buy and last sell (or buy + 200 blocks if open)
                end_blk = d_last_sell or (d_first_buy + 200)
                if d_first_buy <= blk <= end_blk and m > peak_mcap:
                    peak_mcap = m
                # exit mcap: D's last sell event mcap (closest sale by D)
                if d_last_sell and blk == d_last_sell and buyer.lower() == D:
                    exit_mcap = m
                # pre-D buyers (any buyer before D)
                if blk < d_first_buy:
                    n_pre_buyers += 1
                    if buyer.lower() in kol_set and buyer.lower() != D:
                        pre_kols.add(buyer.lower())
                # co-KOLs near D's buy
                if d_first_buy - 2 <= blk <= d_first_buy + 2 and buyer.lower() != D:
                    if buyer.lower() in kol_set:
                        co_kols.add(buyer.lower())

            d_tokens[tok].update({
                "entry_mcap_usd": entry_mcap,
                "peak_mcap_usd": peak_mcap,
                "exit_mcap_usd": exit_mcap,
                "n_pre_buyers": n_pre_buyers,
                "n_pre_kols": len(pre_kols),
                "n_co_kols": len(co_kols),
                "entry_offset": (d_first_buy - d_tokens[tok]["create_block"])
                                 if d_tokens[tok].get("create_block") else None,
                "hold_blocks": (d_last_sell - d_first_buy) if d_last_sell else None,
            })
        print(f"  batch {i//BATCH+1}/{(total-1)//BATCH+1}", flush=True)
    print(f"  done ({time.time()-t2:.1f}s)")

    # Step 4 — write CSV
    fields = ["token","status","paid_bnb","recv_bnb","pnl_bnb","pnl_usd",
              "n_buys","n_sells","dev_wallet","tier","curated_kols_b10",
              "holders_b10","entry_offset","entry_mcap_usd","peak_mcap_usd",
              "exit_mcap_usd","hold_blocks","first_buy_qi_bnb",
              "n_pre_buyers","n_pre_kols","n_co_kols","create_ts"]
    with open(OUT_CSV, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for v in d_tokens.values():
            v["pnl_usd"] = v["pnl_bnb"] * BNB_USD
            row = {k: v.get(k) for k in fields}
            w.writerow(row)
    print(f"\nRaw CSV: {OUT_CSV} ({OUT_CSV.stat().st_size//1024:,} KB)")

    # ─── Aggregations ──────────────────────────────────────────────────
    realized = [v for v in d_tokens.values() if v["status"] == "REALIZED"]
    opens    = [v for v in d_tokens.values() if v["status"] == "OPEN"]
    n_realz = len(realized)
    n_open  = len(opens)
    total_pnl = sum(v["pnl_usd"] for v in realized)
    n_wins = sum(1 for v in realized if v["pnl_bnb"] > 0)
    avg_pnl = total_pnl / max(1, n_realz)

    paid_open = sum(v["paid_bnb"] for v in opens)

    sizes = [v["first_buy_qi_bnb"] for v in realized if v["first_buy_qi_bnb"]]
    p10_sz, p25_sz, p50_sz, p75_sz, p90_sz = (quantiles(sizes, n=10)[0],
        quantiles(sizes, n=4)[0], quantiles(sizes, n=4)[1],
        quantiles(sizes, n=4)[2], quantiles(sizes, n=10)[8])

    offs = [v["entry_offset"] for v in realized if v.get("entry_offset") is not None]
    p25_off, p50_off, p75_off = quantiles(offs, n=4)
    p90_off = quantiles(offs, n=10)[8]

    holds = [v["hold_blocks"] for v in realized if v.get("hold_blocks") is not None]
    p25_h, p50_h, p75_h = quantiles(holds, n=4)
    p90_h = quantiles(holds, n=10)[8]

    em_list = [v["entry_mcap_usd"] for v in realized if v["entry_mcap_usd"] > 0]
    p25_em, p50_em, p75_em = quantiles(em_list, n=4)
    p90_em = quantiles(em_list, n=10)[8]

    # P&L distribution
    sorted_pnl = sorted(realized, key=lambda v: -v["pnl_usd"])
    pnl_top5  = sum(v["pnl_usd"] for v in sorted_pnl[:max(1, n_realz//20)])
    pnl_top10 = sum(v["pnl_usd"] for v in sorted_pnl[:max(1, n_realz//10)])
    pnl_top20 = sum(v["pnl_usd"] for v in sorted_pnl[:max(1, n_realz//5)])
    pnl_bottom20 = sum(v["pnl_usd"] for v in sorted_pnl[-max(1, n_realz//5):])

    n_pre_dist = Counter(v["n_pre_kols"] for v in realized if "n_pre_kols" in v)
    n_co_dist = Counter(v["n_co_kols"] for v in realized if "n_co_kols" in v)

    tier_pnl = defaultdict(lambda: {"n": 0, "wins": 0, "pnl": 0.0, "size": 0.0})
    for v in realized:
        s = tier_pnl[v.get("tier", "?")]
        s["n"] += 1
        s["pnl"] += v["pnl_usd"]
        s["size"] += v["first_buy_qi_bnb"] or 0
        if v["pnl_bnb"] > 0:
            s["wins"] += 1

    # Time of day (JST)
    from datetime import timezone, timedelta
    JST = timezone(timedelta(hours=9))
    hour_buys = Counter()
    hour_pnl = defaultdict(float)
    for v in realized:
        ts = v.get("create_ts")
        if ts:
            try:
                h = ts.astimezone(JST).hour
                hour_buys[h] += 1
                hour_pnl[h] += v["pnl_usd"]
            except Exception:
                pass

    # Mult distribution
    mult_list = []
    for v in realized:
        if v["entry_mcap_usd"] > 0 and v.get("exit_mcap_usd"):
            mult_list.append(v["exit_mcap_usd"] / v["entry_mcap_usd"])
    pct_lt_05 = sum(1 for m in mult_list if m < 0.5) / max(1, len(mult_list)) * 100
    pct_lt_07 = sum(1 for m in mult_list if m < 0.7) / max(1, len(mult_list)) * 100
    pct_lt_10 = sum(1 for m in mult_list if m < 1.0) / max(1, len(mult_list)) * 100
    pct_ge_15 = sum(1 for m in mult_list if m >= 1.5) / max(1, len(mult_list)) * 100
    pct_ge_20 = sum(1 for m in mult_list if m >= 2.0) / max(1, len(mult_list)) * 100
    pct_ge_50 = sum(1 for m in mult_list if m >= 5.0) / max(1, len(mult_list)) * 100

    # Position-vs-PnL: does D size up on winners?
    big_pos = sorted(realized, key=lambda v: -(v["first_buy_qi_bnb"] or 0))
    big25 = big_pos[:n_realz//4]
    sml25 = big_pos[-n_realz//4:]
    big_winrate = sum(1 for v in big25 if v["pnl_bnb"]>0) / max(1,len(big25)) * 100
    sml_winrate = sum(1 for v in sml25 if v["pnl_bnb"]>0) / max(1,len(sml25)) * 100
    big_avg = sum(v["pnl_usd"] for v in big25) / max(1,len(big25))
    sml_avg = sum(v["pnl_usd"] for v in sml25) / max(1,len(sml25))

    # Hold-vs-PnL: does longer hold help?
    hold_buckets = defaultdict(lambda: {"n":0, "pnl":0.0, "wins":0})
    for v in realized:
        if v.get("hold_blocks") is None: continue
        h = v["hold_blocks"]
        b = ("≤5" if h <= 5 else "6-30" if h <= 30 else "31-100" if h <= 100
             else "101-200" if h <= 200 else ">200")
        s = hold_buckets[b]
        s["n"] += 1; s["pnl"] += v["pnl_usd"]
        if v["pnl_bnb"] > 0: s["wins"] += 1

    # ─── Markdown ──────────────────────────────────────────────────────
    md = []
    md.append(f"# KOL D — full trading playbook (2026-05-03)\n")
    md.append(f"D's wallet: `{D}`\n")
    md.append(f"Sample window: {n_realz + n_open:,} unique D-tokens "
              f"({n_realz:,} fully realized, {n_open:,} positions still open)\n")

    md.append("## 1. Headline P&L (REALIZED only)")
    md.append(f"- **Total realized P&L: ${total_pnl:+,.0f}** "
              f"({n_realz:,} round-trips)")
    md.append(f"- **Win rate: {100*n_wins/n_realz:.1f}%** "
              f"({n_wins:,}W / {n_realz-n_wins:,}L)")
    md.append(f"- **Per-trade avg: ${avg_pnl:+,.2f}**")
    md.append(f"- Concentration: top 5% = ${pnl_top5:+,.0f} "
              f"({100*pnl_top5/total_pnl:.0f}%);  top 10% = ${pnl_top10:+,.0f} "
              f"({100*pnl_top10/total_pnl:.0f}%);  top 20% = ${pnl_top20:+,.0f} "
              f"({100*pnl_top20/total_pnl:.0f}%)")
    md.append(f"- Bottom 20% drag: ${pnl_bottom20:+,.0f}")
    md.append(f"- Open (unrealized) BNB at risk: {paid_open:,.1f} BNB "
              f"(~${paid_open*BNB_USD:,.0f})")
    md.append("")

    md.append("## 2. Position sizing (BNB on first buy)")
    md.append(f"- p10={p10_sz:.4f}  p25={p25_sz:.4f}  "
              f"**p50={p50_sz:.3f} BNB (${p50_sz*BNB_USD:.0f})**  "
              f"p75={p75_sz:.3f}  p90={p90_sz:.3f}")
    md.append(f"- Mean: {mean(sizes):.3f} BNB (${mean(sizes)*BNB_USD:.0f})")
    md.append(f"- p10/p90 spread: {p90_sz/max(p10_sz,1e-9):.0f}× — "
              f"{'highly variable' if p90_sz/max(p10_sz,1e-9)>5 else 'consistent'}")
    md.append("")

    md.append("## 3. Entry timing (blocks after token creation)")
    md.append(f"- p25={p25_off:.0f}  **p50={p50_off:.0f} blocks "
              f"(~{p50_off*0.45:.1f}s)**  p75={p75_off:.0f}  p90={p90_off:.0f}")
    md.append(f"- Within 5 blocks: {100*sum(1 for o in offs if o<=5)/len(offs):.1f}%")
    md.append(f"- Within 10 blocks: {100*sum(1 for o in offs if o<=10)/len(offs):.1f}%")
    md.append(f"- Within 30 blocks: {100*sum(1 for o in offs if o<=30)/len(offs):.1f}%")
    md.append("")

    md.append("## 4. Hold time")
    md.append(f"- p25={p25_h:.0f}  **p50={p50_h:.0f} blocks "
              f"(~{p50_h*0.45:.1f}s)**  p75={p75_h:.0f}  p90={p90_h:.0f}")
    md.append("\n| Hold range | n | Win % | Total $ | Per-trade |")
    md.append("|---|---|---|---|---|")
    for label in ["≤5", "6-30", "31-100", "101-200", ">200"]:
        s = hold_buckets.get(label)
        if not s or s["n"] == 0: continue
        md.append(f"| {label}blk | {s['n']:,} | {100*s['wins']/s['n']:.1f}% | "
                  f"${s['pnl']:+,.0f} | ${s['pnl']/s['n']:+.2f} |")
    md.append("")

    md.append("## 5. Exit-multiplier distribution")
    md.append(f"- exit < 0.5× entry: {pct_lt_05:.1f}%")
    md.append(f"- exit < 0.7×: {pct_lt_07:.1f}%")
    md.append(f"- exit < 1.0× (any loss): {pct_lt_10:.1f}%")
    md.append(f"- exit ≥ 1.5×: {pct_ge_15:.1f}%")
    md.append(f"- exit ≥ 2.0×: {pct_ge_20:.1f}%")
    md.append(f"- exit ≥ 5.0×: {pct_ge_50:.1f}%")
    md.append("")

    md.append("## 6. KOLs that bought BEFORE D (clean-KOL set, 132)")
    md.append("```")
    for k in sorted(n_pre_dist.keys())[:8]:
        v = n_pre_dist[k]
        md.append(f"  {k} prior KOLs: {v:>5,} tokens "
                  f"({100*v/n_realz:.1f}%)")
    md.append("```")
    md.append("D leads vs follows: " +
              ("MOSTLY LEADS" if n_pre_dist.get(0,0) > n_realz*0.5 else "MOSTLY FOLLOWS"))
    md.append("")

    md.append("## 7. Co-KOL pattern within ±2 blocks of D")
    md.append("```")
    for k in sorted(n_co_dist.keys())[:8]:
        v = n_co_dist[k]
        md.append(f"  {k} co-KOLs: {v:>5,} tokens "
                  f"({100*v/n_realz:.1f}%)")
    md.append("```")
    md.append("")

    md.append("## 8. Dev-tier preference")
    md.append("| Tier | Trades | Win % | Total P&L | Per-trade | Avg size BNB |")
    md.append("|---|---|---|---|---|---|")
    for tier in ["A_elite","B_proven","C_active","D_known","F_unknown","?"]:
        s = tier_pnl.get(tier)
        if not s or s["n"] == 0: continue
        md.append(f"| {tier} | {s['n']:,} | {100*s['wins']/s['n']:.1f}% | "
                  f"${s['pnl']:+,.0f} | ${s['pnl']/s['n']:+.2f} | "
                  f"{s['size']/s['n']:.3f} |")
    md.append("")

    md.append("## 9. Position-size signal (does D size up on winners?)")
    md.append(f"- Top 25% biggest positions: win {big_winrate:.1f}%, "
              f"avg ${big_avg:+,.2f}/trade")
    md.append(f"- Bottom 25% smallest positions: win {sml_winrate:.1f}%, "
              f"avg ${sml_avg:+,.2f}/trade")
    md.append(f"- Verdict: " +
              ("D KNOWS THE SIGNAL — sizes up on winners" if big_avg > sml_avg
               else "no clear edge in position sizing"))
    md.append("")

    md.append("## 10. Time-of-day (token creation, JST hour)")
    md.append("```")
    max_h = max(hour_buys.values()) if hour_buys else 1
    for h in range(24):
        n = hour_buys.get(h, 0)
        pnl = hour_pnl.get(h, 0)
        bar = "█" * int(n / max_h * 30)
        md.append(f"  {h:02d}:00 JST  n={n:>3}  pnl=${pnl:+8,.0f}  {bar}")
    md.append("```")
    md.append("")

    md.append("## 11. Entry mcap distribution (USD)")
    md.append(f"- p25=${p25_em:,.0f}  **p50=${p50_em:,.0f}**  "
              f"p75=${p75_em:,.0f}  p90=${p90_em:,.0f}")
    md.append(f"- Mean: ${mean(em_list):,.0f}")
    md.append("")

    md.append("---\n## Bot rules — 'trade like D'\n")
    md.append("Entry gate (must satisfy ALL):")
    md.append(f"  1. Token age: enter within ≤{p75_off:.0f} blocks of creation "
              f"(p75 of D's window)")
    md.append(f"  2. Entry mcap: in [${p25_em:,.0f}, ${p75_em:,.0f}] sweet spot")
    md.append(f"  3. Dev tier: bias to "
              + ", ".join(f"{t} (${tier_pnl[t]['pnl']/tier_pnl[t]['n']:+.0f}/trade)"
                          for t in sorted(tier_pnl, key=lambda k: -tier_pnl[k]['pnl']/max(1,tier_pnl[k]['n']))[:3]))
    md.append("")
    md.append("Position sizing:")
    md.append(f"  - Default: {p50_sz:.3f} BNB. Cap at {p90_sz:.3f}.")
    md.append(f"  - At retail constraint (0.03 BNB user max), this is "
              f"{0.03/p50_sz:.1%} of D's typical size — expect "
              f"{0.03/p50_sz:.1%}× of D's per-trade $ profit.")
    md.append("")
    md.append("Exit policy:")
    md.append(f"  - Hard timeout: {p75_h:.0f} blocks (~{p75_h*0.45:.0f}s) — "
              f"D's p75 hold time")
    md.append(f"  - SL: tight. {pct_lt_05:.0f}% of D's exits are <0.5× — D "
              f"never lets positions decay")
    md.append(f"  - TP: don't be greedy. Only {pct_ge_20:.1f}% of D's exits "
              f"≥2×, only {pct_ge_50:.1f}% ≥5×. Most are <1.5×.")

    OUT_MD.write_text("\n".join(md))
    print(f"Findings: {OUT_MD}\n")

    print("=" * 75)
    print(f"  D realized PnL: ${total_pnl:+,.0f}  on {n_realz:,} round-trips "
          f"({100*n_wins/n_realz:.1f}% win, ${avg_pnl:+.2f}/trade)")
    print(f"  Open positions:  {n_open:,} (paid {paid_open:.1f} BNB still in)")
    print(f"  Median position: {p50_sz:.3f} BNB (${p50_sz*BNB_USD:.0f})")
    print(f"  Median entry:    +{p50_off:.0f}blk after creation "
          f"(~{p50_off*0.45:.1f}s)")
    print(f"  Median hold:     {p50_h:.0f}blk (~{p50_h*0.45:.1f}s)")
    print(f"  ≥2× exits: {pct_ge_20:.1f}%   ≥5×: {pct_ge_50:.1f}%   "
          f"<0.5×: {pct_lt_05:.1f}%")
    print(f"  Top 10% trades carry {100*pnl_top10/total_pnl:.0f}% of P&L")
    print("=" * 75)


if __name__ == "__main__":
    main()
