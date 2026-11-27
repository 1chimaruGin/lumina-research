"""
v2_full_pipeline_backtest.py — combine all signals (dev × theme × v2 health)
with block-3 entry decision and realistic P&L computation.

Tests THREE filters against each other:
  Filter A: dev × theme score (existing top-1%)
  Filter B: v2 launch_health score (new health signal)
  Filter C: combined (dev × theme × health) — top-N% of combined

For each filter, simulate:
  - Entry at block 3 first event (cheapest decision point)
  - BUT: launch_health requires observation up to block 10 → for filter B/C, decision happens at block 10, entry at block 10
  - Filter A can decide at block 3 (uses precomputed dev/theme only)
  - SL=30%, TP=2x, hold=200 blocks, size=0.03 BNB

Question: does v2 launch-health (or its combination with dev × theme) push
the realized PnL meaningfully higher at the top filter band?
"""
import csv, json, math, sys, re, time
from collections import defaultdict
from pathlib import Path
sys.path.insert(0, "/home/kyi/LuminaV2/onchain/launchpad-snipe/tools")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "launch_health" / "tools"))
from db import get_client
from launch_health_v2 import TokenStateV2, update_state_v2, score_v2

ROOT = Path("/home/kyi/LuminaV2/onchain/research")
BNB_USD = 640.0
SIZE_BNB = 0.03
FEE = 0.01
GAS = 0.00056


def slip(s, m): return min(0.5, s/(m/BNB_USD)) if m > 0 else 0.5


def realized_pnl(em, ex):
    if em <= 0 or ex <= 0: return 0
    si = slip(SIZE_BNB, em); so = slip(SIZE_BNB, ex)
    g = ex/em
    return (SIZE_BNB * g * (1-FEE-si) * (1-FEE-so) - SIZE_BNB - GAS) * BNB_USD


def mcap_from(qi, to):
    if not to or to == 0: return 0
    return (qi/to) * 1e9 * BNB_USD


def simulate_from_block(events, entry_block, sl_pct=0.30, tp_x=2.0, hold_blocks=200):
    entry = next((e for e in events if e["off"] >= entry_block), None)
    if entry is None: return None
    em = mcap_from(entry["qi"], entry["to"])
    if em <= 500 or em > 50_000: return None
    sl_thresh = em * (1 - sl_pct)
    tp_thresh = em * tp_x
    last = em
    for e in events:
        if e["off"] <= entry["off"]: continue
        if e["off"] > entry["off"] + hold_blocks: break
        m = mcap_from(e["qi"], e["to"])
        if m <= 0: continue
        if m > em*50 and e["qi"] < 1e15: continue
        last = m
        if m <= sl_thresh: return ("sl", em, m, realized_pnl(em, m))
        if m >= tp_thresh: return ("tp", em, tp_thresh, realized_pnl(em, tp_thresh))
    return ("end", em, last, realized_pnl(em, last))


# Theme regexes (subset that mattered)
THEME_REGEX = {
    "cz_4":[r"4444"], "floki":[r"\bfloki\b"], "china_general":[r"china", r"中国"],
    "cz_general":[r"\bcz\b", r"changpeng", r"赵长鹏"], "trump":[r"trump", r"特朗普"],
    "cz_freedom_of_money":[r"freedom\s*of\s*money", r"财富自由"],
    "pepe":[r"\bpepe\b"], "moutai":[r"moutai", r"茅台"],
    "edgy_explicit":[r"\bf[u\*]ck\b", r"\bsex\b"], "bonk_wif":[r"\bbonk\b", r"\bwif\b"],
    "ghibli":[r"ghibli"], "kungfu_wuxia":[r"功夫", r"武侠"],
    "shiba":[r"\bshib"], "deepseek":[r"deepseek"], "kpop":[r"\bbts\b", r"kpop"],
    "pokemon":[r"pokemon"], "tiger":[r"\btiger\b", r"老虎"],
    "asteroid_meteor":[r"asteroid"], "bnb_season":[r"bnb\s*season"],
    "ai_buzz":[r"\bai\b"], "elon_musk":[r"elon"],
    "xi_jinping":[r"xi\s*jinping", r"习近平"],
}
THEME_MULT = {
    "cz_4":1.5, "floki":1.5, "china_general":1.4, "cz_general":1.4,
    "trump":1.3, "asteroid_meteor":1.3, "cz_freedom_of_money":1.3,
    "pepe":1.2, "moutai":1.2, "edgy_explicit":1.15, "bonk_wif":1.2,
    "ghibli":1.2, "kungfu_wuxia":1.2, "shiba":1.2, "deepseek":1.2, "kpop":1.2,
    "pokemon":1.15, "tiger":1.15,
    "bnb_season":0.7, "ai_buzz":0.85, "elon_musk":0.85, "xi_jinping":0.0,
}
THEME_C = {n: [re.compile(p, re.IGNORECASE | re.UNICODE) for p in pp]
           for n, pp in THEME_REGEX.items()}


def theme_mult(name, sym):
    full = (name or "") + " " + (sym or "")
    mults = [THEME_MULT.get(t, 1.0) for t, rxs in THEME_C.items()
             if any(rx.search(full) for rx in rxs)]
    if not mults: return 1.0
    m = 1.0
    for x in mults: m *= x
    return min(2.0, max(0.0, m))


def quant(xs, q):
    s = sorted(xs)
    return s[int(q*(len(s)-1))] if s else 0


def main():
    c = get_client()
    c.command("SET max_memory_usage=15000000000")

    print("Loading dev scores…")
    dev_scores = {}
    for r in csv.DictReader(open(ROOT / "2026-05-01_dev_scores.csv")):
        dev_scores[r["dev_wallet"].lower()] = float(r["composite_score"])
    top = sorted(dev_scores.items(), key=lambda x: -x[1])[:500]
    target_devs = {d for d, s in top}
    print(f"  {len(target_devs):,} top-500 devs")

    print("Pulling events…")
    devs_csv = "','".join(target_devs)
    rows = c.query(f"""
      SELECT b.token_addr, ts.dev_wallet, ts.first_block, ts.migrated,
             tm.name, tm.symbol,
             b.block, b.is_buy, b.buyer, b.quote_in, b.tokens_out, b.log_index
      FROM lumina.token_buyers b
      INNER JOIN lumina.token_summary ts ON b.token_addr = ts.token_addr
      LEFT JOIN lumina.token_metadata tm ON b.token_addr = tm.token_addr
      WHERE ts.launchpad = 'fourmeme'
        AND ts.dev_wallet IN ('{devs_csv}')
        AND b.block - ts.first_block BETWEEN 0 AND 250
        AND b.tokens_out > 0
      ORDER BY b.token_addr, b.block, b.log_index
    """).result_rows
    print(f"  {len(rows):,} events")

    tokens = defaultdict(lambda: {"events": [], "meta": None})
    for r in rows:
        tok = r[0]
        if tokens[tok]["meta"] is None:
            tokens[tok]["meta"] = {
                "dev": (r[1] or "").lower(),
                "first_block": int(r[2]),
                "migrated": int(r[3] or 0),
                "name": r[4] or "",
                "symbol": r[5] or "",
            }
        tokens[tok]["events"].append({
            "off": int(r[6]) - int(r[2]),
            "is_buy": bool(r[7]),
            "actor": (r[8] or "").lower(),
            "qi": int(r[9] or 0),
            "to": int(r[10] or 0),
            "li": int(r[11]),
        })

    print(f"\nProcessing {len(tokens):,} tokens…")
    results = []
    for tok, td in tokens.items():
        meta = td["meta"]
        events = td["events"]
        ds = dev_scores.get(meta["dev"], 0.0)
        tm = theme_mult(meta["name"], meta["symbol"])
        score_dev_theme = ds * tm

        # Compute v2 health by replaying through block 10
        state = TokenStateV2(token_addr=tok, dev_wallet=meta["dev"],
                             create_block=meta["first_block"])
        for e in events:
            if e["off"] > 10: break
            update_state_v2(state, block=meta["first_block"]+e["off"],
                            log_index=e["li"], is_buy=e["is_buy"],
                            actor=e["actor"], quote_in=e["qi"], tokens_out=e["to"])
        h = score_v2(state)

        # Two simulations:
        sim_b3  = simulate_from_block(events, 3)
        sim_b10 = simulate_from_block(events, 10)
        if not (sim_b3 or sim_b10): continue

        results.append({
            "token": tok,
            "score_dev_theme": score_dev_theme,
            "health_combined": h.combined,
            "score_combined": score_dev_theme * (1 + 5 * h.combined),  # additive boost
            "migrated": meta["migrated"],
            "em_b3": sim_b3[1] if sim_b3 else None,
            "pnl_b3": sim_b3[3] if sim_b3 else None,
            "reason_b3": sim_b3[0] if sim_b3 else None,
            "em_b10": sim_b10[1] if sim_b10 else None,
            "pnl_b10": sim_b10[3] if sim_b10 else None,
            "reason_b10": sim_b10[0] if sim_b10 else None,
            "n_holders_b10": h.n_holders_b10,
            "top1_pct": h.top1_pct,
            "dev_sold": h.dev_sold,
        })
    print(f"  {len(results):,} simulations complete")

    # === Comparison: filter by which signal, simulate at which block ===
    print(f"\n=== Filter strategy comparison ===")
    print(f"{'strategy':<32} {'n':>6} {'total':>11} {'/trd':>7} {'win%':>6}")
    print("-" * 75)

    def report(label, filtered, eb_key="pnl_b3"):
        sub = [r for r in filtered if r[eb_key] is not None]
        n = len(sub)
        tot = sum(r[eb_key] for r in sub)
        avg = tot / max(1, n)
        wins = sum(1 for r in sub if r[eb_key] > 0)
        wp = 100*wins/max(1, n)
        print(f"{label:<32} {n:>6,} {tot:>+11,.0f} {avg:>+7.2f} {wp:>5.1f}%")

    # Sort by various filters, take top 1%
    n_top = max(1, int(len(results) * 0.01))

    # Filter A: dev × theme only, entry @ block 3
    sa = sorted(results, key=lambda r: -r["score_dev_theme"])
    report("[A] top1% dev*theme  → b3", sa[:n_top], "pnl_b3")
    report("[A] top1% dev*theme  → b10", sa[:n_top], "pnl_b10")

    # Filter B: health only, entry @ block 10 (need b10 obs)
    sb = sorted(results, key=lambda r: -r["health_combined"])
    report("[B] top1% v2_health  → b10", sb[:n_top], "pnl_b10")

    # Filter C: combined, entry @ block 10 (because health needs b10)
    sc = sorted(results, key=lambda r: -r["score_combined"])
    report("[C] top1% combined   → b10", sc[:n_top], "pnl_b10")

    # NEW Filter D: dev × theme filter (decide at b3) AND health veto check at b10
    # Strategy: enter at b3 IF dev × theme is high, then exit at b10 if health is bad.
    # This is conceptually "enter cheap, validate fast"
    print(f"\n=== Two-stage strategy: enter at b3 by dev*theme, exit at b10 if health<0.5 ===")
    n_top = max(1, int(len(results) * 0.01))
    top_by_dt = sorted(results, key=lambda r: -r["score_dev_theme"])[:n_top]
    n_kept = 0; n_vetoed = 0
    pnl_total = 0.0
    pnl_vetoed_replaced = 0.0
    for r in top_by_dt:
        if r["pnl_b3"] is None: continue
        if r["health_combined"] < 0.5 and not r["dev_sold"]:
            # Veto at b10: assume we'd sell ~at the b10 mcap (close approximation: PnL ≈ pnl_b10)
            # If pnl_b10 still computable, use it; else skip
            n_vetoed += 1
            if r["pnl_b10"] is not None:
                # Assume veto → exit at b10 entry price (no further upside/downside)
                # In reality we'd sell our b3 position at b10 mcap. Simplification:
                # use b10 mcap as exit for the b3 buy.
                if r["em_b3"] and r["em_b10"]:
                    pnl_vetoed = realized_pnl(r["em_b3"], r["em_b10"])
                    pnl_total += pnl_vetoed
        else:
            n_kept += 1
            pnl_total += r["pnl_b3"]
    print(f"  kept: {n_kept}  vetoed_at_b10: {n_vetoed}  total PnL: ${pnl_total:+,.0f}")

    # P&L per day estimate (487 days)
    print(f"\n=== P&L/day estimates (487-day window) ===")
    for label, sl, eb in [
        ("dev*theme top-1% → b3",   sa[:n_top], "pnl_b3"),
        ("dev*theme top-1% → b10",  sa[:n_top], "pnl_b10"),
        ("health top-1% → b10",     sb[:n_top], "pnl_b10"),
        ("combined top-1% → b10",   sc[:n_top], "pnl_b10"),
    ]:
        sub = [r for r in sl if r[eb] is not None]
        tot = sum(r[eb] for r in sub)
        print(f"  {label:<35}: ${tot/487:+.2f}/day  ({len(sub)} trades over 487 days)")

    # Save
    out_csv = ROOT / "2026-05-01_v2_pipeline.csv"
    with open(out_csv, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(results[0].keys()))
        w.writeheader()
        w.writerows(results)
    print(f"\nSaved {out_csv}")


if __name__ == "__main__":
    main()
