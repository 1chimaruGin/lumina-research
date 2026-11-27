#!/usr/bin/env python3
"""
track5_smart_score.py — SMART_SCORE: enriched launchpad scorer re-grid.

Improvements over the original launchpad_scorer_backtest.py:
  - Signal A: _smart_snipers (2,527 wallets, Track 2) replaces _kol_clean (132)
  - Signal F: dev_tier weight from _dev_tiers (Track 4): ALPHA=3, SOLID=2, PROVEN=1
  - Signal G: theme boost — CHINA/ASIAN/FREEDOM/BNB names (Track 3)
  - Signal H: HARD GATE — drop MAGA/ANIMAL/LISTING/SPAM_URL/MEME_CHAR names

Universe: tokens from devs in {ALPHA, SOLID, PROVEN} tiers.
Entry: first event at block >= create+3 (after the 0-2 scoring window).
Exit: D-kelly adaptive (arm=+20%, trail=10%, hard_SL=-30%, max_hold=200 blk).
Costs: 0.03 BNB, 1% fee/side + size-aware slip + 1 gwei gas.

Output: per-token CSV + score-bucket win%/$ table + threshold ladder.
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

ARM_PCT = 0.20
TRAIL_PCT = 0.10
HARD_SL_PCT = 0.30
MAX_HOLD_BLK = 200
ENTRY_OFFSET = 3
FILL_RATE_MIN_BNB_2BLK = 0.3

W_HIGH = 3
W_MED  = 2

# Theme keyword sets (from Track 3)
THEME_BOOST = {
    "china": ["china","chinese","中国","xi","习","mao","毛","ccp","中共",
              "金狗","财神","福","龙","蜂蜜","微博","金","财","猪","鸡","凤",
              "兔","鼠","蛇","马","羊","猴","狗","币安","何一"],
    "freedom": ["freedom","liberty","free","money","rich","wealth"],
    "bnb": ["bnb","binance","cz","heiyi","ceo","yzy","binanci"],
}
THEME_BLOCK = [
    "trump","maga","biden","kamala","rfk","harris",          # MAGA
    "doge","shiba","inu","hamster",                          # ANIMAL_CRYPTO
    "listing","launchpad","launchpool",                      # EXCHANGE_LISTING
    "http","www",".com",".io",".xyz","t.me","telegram","://", # SPAM_URL
    "wojak","gigachad","ngmi","wagmi",                       # MEME_CHAR
]

OUT_CSV = Path("/home/kyi/LuminaV2/onchain/research/2026-05-15_smart_score.csv")
OUT_MD  = Path("/home/kyi/LuminaV2/onchain/research/2026-05-15_smart_score.md")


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


def sim_adaptive(events, em):
    sl_thresh = em * (1 - HARD_SL_PCT)
    arm_thresh = em * (1 + ARM_PCT)
    armed = False
    peak = em
    last = em
    for e in events:
        m = mcap(e[0], e[1])  # quote_in, tokens_out
        if m <= 0: continue
        if m > em * 50 and e[0] < 1e15: continue
        last = m
        if m > peak: peak = m
        if not armed and peak >= arm_thresh:
            armed = True
        if m <= sl_thresh:
            return pnl_copy(em, m), "sl"
        if armed and m <= peak * (1 - TRAIL_PCT):
            return pnl_copy(em, m), "trail"
    return pnl_copy(em, last), "end"


def theme_of(name, symbol):
    text = (str(name) + " " + str(symbol)).lower()
    for kw in THEME_BLOCK:
        if kw in text:
            return "BLOCK"
    for theme, kws in THEME_BOOST.items():
        for kw in kws:
            if kw.lower() in text:
                return theme.upper()
    return "NEUTRAL"


def main():
    c = get_client()
    c.command("SET max_memory_usage=12000000000")

    # 1. Universe: tokens from ALPHA/SOLID/PROVEN devs
    print("[1/4] Loading universe (ALPHA/SOLID/PROVEN dev tokens)…")
    t0 = time.time()
    rows = c.query("""
        SELECT t.token_addr, t.dev_wallet, t.create_block,
               dt.tier, tm.name, tm.symbol
        FROM tokens t
        INNER JOIN _dev_tiers dt ON dt.dev_wallet = t.dev_wallet
        INNER JOIN features_mig f ON f.token_addr = t.token_addr
        LEFT JOIN token_metadata tm ON tm.token_addr = t.token_addr
        WHERE dt.tier IN ('ALPHA','SOLID','PROVEN')
          AND f.buyers_b3 >= 2
        ORDER BY t.create_block DESC
        LIMIT 25000
    """).result_rows
    print(f"  {len(rows):,} candidate tokens ({time.time()-t0:.0f}s)")

    tier_w = {"ALPHA": 3, "SOLID": 2, "PROVEN": 1}
    tokens = []
    for r in rows:
        tok, dev, cb, tier, nm, sym = r
        th = theme_of(nm or "", sym or "")
        tokens.append({"addr": tok, "dev": dev, "cb": cb, "tier": tier,
                        "theme": th, "name": (nm or "")[:30]})

    # Smart-sniper set in memory
    ss_rows = c.query("SELECT wallet FROM _smart_snipers").result_rows
    smart_set = {r[0].lower() for r in ss_rows}
    print(f"  smart_snipers loaded: {len(smart_set):,}")

    # 2. Pull events + score + simulate
    print("[2/4] Pulling events, scoring, simulating…")
    BATCH = 1500
    records = []
    skipped = defaultdict(int)
    t1 = time.time()
    for i in range(0, len(tokens), BATCH):
        batch = tokens[i:i+BATCH]
        toks = "','".join(t["addr"] for t in batch)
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

        for ti in batch:
            tok = ti["addr"]
            # HARD GATE H: theme blocklist
            if ti["theme"] == "BLOCK":
                skipped["theme_block"] += 1
                continue
            evs = per_tok.get(tok, [])
            if len(evs) < 3:
                skipped["too_few_events"] += 1
                continue
            cb = ti["cb"]
            sw = [e for e in evs if e[1] - cb <= 2]            # scoring window 0-2
            b1 = [e for e in sw if e[1] - cb <= 1]
            b2 = [e for e in sw if e[1] - cb == 2]

            # A: smart-sniper in block 0-1 (HIGH 3)
            ss_b1 = {e[4].lower() for e in b1
                     if e[3] == 1 and e[4].lower() in smart_set}
            sig_A = len(ss_b1) >= 1

            # B: no whale >30% (MED 2)
            buys = [(e[4].lower(), e[5]) for e in sw if e[3] == 1]
            tot_bnb = sum(q for _, q in buys)
            if buys and tot_bnb > 0:
                bb = defaultdict(float)
                for w, q in buys: bb[w] += q
                sig_B = (max(bb.values()) / tot_bnb) <= 0.30
            else:
                sig_B = False

            # C: velocity b1->b2 >= 1.5x (HIGH 3)
            nb1 = sum(1 for e in b1 if e[3] == 1)
            nb2 = sum(1 for e in b2 if e[3] == 1)
            sig_C = (nb1 >= 1) and (nb2 >= 1.5 * nb1)

            # D: fast fill (MED 2)
            sig_D = tot_bnb >= FILL_RATE_MIN_BNB_2BLK

            # E: zero sells in block 2 (MED 2)
            sig_E = sum(1 for e in b2 if e[3] == 0) == 0

            # F: dev tier weight (HIGH base 3 scaled by tier)
            sig_F_w = tier_w[ti["tier"]]   # 3/2/1

            # G: theme boost (MED 2)
            sig_G = ti["theme"] in ("CHINA", "ASIAN", "FREEDOM", "BNB")

            score = (W_HIGH * (sig_A + sig_C)
                     + W_MED * (sig_B + sig_D + sig_E + sig_G)
                     + sig_F_w)

            # Entry at create+3
            entry_ev = next((e for e in evs if e[1] - cb >= ENTRY_OFFSET), None)
            if not entry_ev:
                skipped["no_entry"] += 1
                continue
            em = mcap(entry_ev[6], entry_ev[7])
            if em <= 0:
                skipped["bad_em"] += 1
                continue
            eb = entry_ev[1]
            post = [(e[6], e[7]) for e in evs
                    if e[1] > eb and e[1] - eb <= MAX_HOLD_BLK]
            pnl, reason = sim_adaptive(post, em)

            records.append({
                "token": tok, "dev": ti["dev"], "tier": ti["tier"],
                "theme": ti["theme"], "name": ti["name"],
                "sig_A": int(sig_A), "sig_B": int(sig_B), "sig_C": int(sig_C),
                "sig_D": int(sig_D), "sig_E": int(sig_E),
                "sig_F_w": sig_F_w, "sig_G": int(sig_G),
                "score": score, "entry_mcap": round(em, 2),
                "ss_in_b1": len(ss_b1),
                "exit_reason": reason, "pnl_usd": round(pnl, 2),
            })
        if (i // BATCH) % 3 == 0:
            print(f"  batch {i//BATCH+1}/{(len(tokens)-1)//BATCH+1}  "
                  f"recs={len(records):,}  ({time.time()-t1:.0f}s)", flush=True)

    print(f"\nSimulated {len(records):,} ({sum(skipped.values()):,} skipped: {dict(skipped)})")

    # 3. Bucket by score
    by_score = defaultdict(lambda: {"n": 0, "pnl": 0.0, "wins": 0,
                                     "trail": 0, "sl": 0, "end": 0})
    for r in records:
        s = by_score[r["score"]]
        s["n"] += 1; s["pnl"] += r["pnl_usd"]
        if r["pnl_usd"] > 0: s["wins"] += 1
        s[r["exit_reason"] if r["exit_reason"] in ("trail","sl") else "end"] += 1

    scores = sorted(by_score.keys())
    tot_n = len(records)
    tot_pnl = sum(r["pnl_usd"] for r in records)
    tot_win = sum(1 for r in records if r["pnl_usd"] > 0)

    # 4. Output
    records.sort(key=lambda r: -r["score"])
    fields = ["row","score","token","name","dev","tier","theme",
              "sig_A","sig_B","sig_C","sig_D","sig_E","sig_F_w","sig_G",
              "entry_mcap","ss_in_b1","exit_reason","pnl_usd"]
    with open(OUT_CSV, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for i, r in enumerate(records, 1):
            r["row"] = i
            w.writerow(r)

    md = ["# SMART_SCORE re-grid (enriched signals) — 2026-05-15\n"]
    md.append("Universe: ALPHA/SOLID/PROVEN dev tokens (Track 4), buyers_b3≥2.")
    md.append(f"Sample: {len(records):,} simulated, {sum(skipped.values()):,} skipped.\n")
    md.append("Signals (max score ≈ 3+3+2+2+2+2 + tierW(1-3) = 17):")
    md.append("- A smart_sniper(2527) in b0-1  HIGH 3")
    md.append("- B no whale >30%               MED 2")
    md.append("- C velocity b1→b2 ≥1.5×        HIGH 3")
    md.append("- D ≥0.3 BNB in 2 blk           MED 2")
    md.append("- E zero sells b2               MED 2")
    md.append("- G theme∈China/Asian/Free/BNB  MED 2")
    md.append("- F dev tier weight             ALPHA=3 SOLID=2 PROVEN=1")
    md.append("- H HARD GATE: drop MAGA/animal/listing/spam names\n")
    md.append(f"Exit: adaptive arm=+{int(ARM_PCT*100)}% trail={int(TRAIL_PCT*100)}% "
              f"SL=−{int(HARD_SL_PCT*100)}% max={MAX_HOLD_BLK}blk\n")
    md.append(f"**Overall: {tot_n:,} trades, "
              f"{100*tot_win/max(1,tot_n):.1f}% win, "
              f"${tot_pnl/max(1,tot_n):+.2f}/trade, ${tot_pnl:+,.0f} total**\n")

    md.append("## Per-score bucket\n")
    md.append("| Score | Trades | Win % | $/trade | Total | trail | sl | end |")
    md.append("|---|---|---|---|---|---|---|---|")
    for s in scores:
        b = by_score[s]
        if b["n"] == 0: continue
        md.append(f"| {s} | {b['n']:,} | {100*b['wins']/b['n']:.1f}% | "
                  f"${b['pnl']/b['n']:+.2f} | ${b['pnl']:+,.0f} | "
                  f"{b['trail']} | {b['sl']} | {b['end']} |")
    md.append("")

    md.append("## Cumulative threshold (score ≥ X)\n")
    md.append("| Score ≥ | Trades | Win % | $/trade | Total | $/day* |")
    md.append("|---|---|---|---|---|---|")
    for th in scores:
        agg = {"n":0,"pnl":0.0,"w":0}
        for s in scores:
            if s >= th:
                agg["n"] += by_score[s]["n"]
                agg["pnl"] += by_score[s]["pnl"]
                agg["w"] += by_score[s]["wins"]
        if agg["n"] == 0: continue
        # crude $/day: assume sample spans ~30 days (25k recent tokens)
        md.append(f"| ≥{th} | {agg['n']:,} | {100*agg['w']/agg['n']:.1f}% | "
                  f"${agg['pnl']/agg['n']:+.2f} | ${agg['pnl']:+,.0f} | "
                  f"${agg['pnl']/30:+.2f} |")
    md.append("\n*$/day assumes ~30-day span for the 25k most-recent tokens — rough.\n")

    md.append("## vs original scorer\n")
    md.append("Original (132-KOL Signal A, binary magnet): 41% win at score≥10, ~breakeven.")
    md.append("This run uses 2,527 smart snipers + dev-tier weight + theme gate.")

    OUT_MD.write_text("\n".join(md))
    print(f"\nMD:  {OUT_MD}")
    print(f"CSV: {OUT_CSV}")
    print(f"\nOverall: {tot_n:,} trades  {100*tot_win/max(1,tot_n):.1f}% win  "
          f"${tot_pnl/max(1,tot_n):+.2f}/trade  ${tot_pnl:+,.0f} total")
    print("\n=== Score ladder ===")
    for s in scores:
        b = by_score[s]
        if b["n"] == 0: continue
        print(f"  score={s:>2}: n={b['n']:>5}  win={100*b['wins']/b['n']:5.1f}%  "
              f"$/trade=${b['pnl']/b['n']:+.2f}  total=${b['pnl']:+,.0f}")


if __name__ == "__main__":
    main()
