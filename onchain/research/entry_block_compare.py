"""
entry_block_compare.py — does entering EARLIER (block 3) beat entering at block 10?

Hypothesis: at block 10 we have enough info (KOL count, holder count) to filter
high-score tokens, BUT mcap has already pumped 2-3× by then. Entering at block 3
sacrifices classification accuracy but gets a better entry price.

For each token in the top-X% by (dev × theme) score:
  - Simulate entry at block 3, 5, 10 separately
  - Compute realized P&L with size=0.03 BNB, fees=1%/side, slip, gas=0.00056 BNB
  - Compare total P&L

This tells us: if we used the score AS A FILTER but moved entry earlier, do we win?
"""
import csv, json, math, sys, re, time
from collections import defaultdict
from pathlib import Path
sys.path.insert(0, "/home/kyi/LuminaV2/onchain/launchpad-snipe/tools")
from db import get_client

ROOT = Path("/home/kyi/LuminaV2/onchain/research")

BNB_USD = 640.0
SIZE_BNB = 0.03
FEE = 0.01
GAS = 0.00056
TOTAL_SUPPLY = 1_000_000_000


def slip(s, m):
    return min(0.5, s / (m / BNB_USD)) if m > 0 else 0.5


def mcap_from(qi, to):
    if not to or to == 0: return 0
    return (qi / to) * 1e9 * BNB_USD


def realized_pnl(em, ex, size_bnb=SIZE_BNB):
    """Compute realized $ P&L for a buy at em, sell at ex."""
    if em <= 0 or ex <= 0: return 0
    si = slip(size_bnb, em); so = slip(size_bnb, ex)
    g = ex / em
    pnl_bnb = size_bnb * g * (1 - FEE - si) * (1 - FEE - so) - size_bnb - GAS
    return pnl_bnb * BNB_USD


def simulate(events, entry_block, sl_pct=0.30, tp_x=2.0, hold_blocks=200):
    """Simulate one trade: enter at first event ≥ entry_block, exit at SL/TP/hold."""
    # Find entry event
    entry_event = None
    for e in events:
        if e["off"] >= entry_block:
            entry_event = e
            break
    if entry_event is None:
        return None
    em = mcap_from(entry_event["qi"], entry_event["to"])
    if em <= 500 or em > 50_000:
        return None  # noise filter

    sl_thresh = em * (1 - sl_pct)
    tp_thresh = em * tp_x
    last_mcap = em
    for e in events:
        if e["off"] <= entry_event["off"]:
            continue
        if e["off"] > entry_event["off"] + hold_blocks:
            break
        m = mcap_from(e["qi"], e["to"])
        if m <= 0: continue
        if m > em * 50 and e["qi"] < 1e15: continue  # noise spike
        last_mcap = m
        if m <= sl_thresh:
            return ("sl", em, m, realized_pnl(em, m))
        if m >= tp_thresh:
            return ("tp", em, tp_thresh, realized_pnl(em, tp_thresh))
    return ("end", em, last_mcap, realized_pnl(em, last_mcap))


# ─────────────────────────────────────────────────────────────────────
# Theme multipliers (same as validate_score_full.py)
# ─────────────────────────────────────────────────────────────────────
THEME_REGEX = {
    "cz_4":[r"4444", r"四四四"],
    "floki":[r"\bfloki\b"],
    "china_general":[r"china", r"chinese", r"中国", r"中華", r"中华"],
    "cz_general":[r"\bcz\b", r"changpeng", r"赵长鹏", r"赵长平"],
    "trump":[r"trump", r"特朗普", r"\bdonald\b"],
    "cz_freedom_of_money":[r"freedom\s*of\s*money", r"财富自由", r"金融自由"],
    "pepe":[r"\bpepe\b"],
    "moutai":[r"moutai", r"茅台"],
    "edgy_explicit":[r"\bf[u\*]ck\b", r"\bsex\b", r"\bporn\b"],
    "bonk_wif":[r"\bbonk\b", r"\bwif\b", r"dogwifhat"],
    "ghibli":[r"ghibli", r"totoro"],
    "kungfu_wuxia":[r"kungfu", r"功夫", r"武侠"],
    "shiba":[r"\bshib", r"shiba"],
    "deepseek":[r"deepseek", r"deep\s*seek"],
    "kpop":[r"\bbts\b", r"blackpink", r"kpop"],
    "pokemon":[r"pokemon", r"pikachu"],
    "tiger":[r"\btiger\b", r"老虎"],
    "asteroid_meteor":[r"asteroid", r"meteor"],
    "bnb_season":[r"bnb\s*season", r"bsc\s*spring"],
    "ai_buzz":[r"\bai\b", r"openai", r"claude"],
    "weibo":[r"weibo", r"微博"],
    "douyin_china":[r"douyin", r"抖音"],
    "elon_musk":[r"elon", r"musk"],
    "vitalik":[r"vitalik"],
    "bezos":[r"bezos"],
    "food":[r"\bfood\b", r"\bpizza\b"],
    "wagmi_gm":[r"wagmi", r"\bgm\b", r"\bngmi\b"],
    "art_paint":[r"\bart\b", r"paint"],
    "xi_jinping":[r"xi\s*jinping", r"习近平"],
}
THEME_MULT = {
    "cz_4":1.5, "floki":1.5, "china_general":1.4, "cz_general":1.4,
    "trump":1.3, "asteroid_meteor":1.3, "cz_freedom_of_money":1.3,
    "pepe":1.2, "moutai":1.2, "pokemon":1.15, "tiger":1.15,
    "edgy_explicit":1.15, "bonk_wif":1.2,
    "ghibli":1.2, "kungfu_wuxia":1.2, "shiba":1.2, "deepseek":1.2, "kpop":1.2,
    "bnb_season":0.7, "ai_buzz":0.85, "weibo":0.85, "douyin_china":0.85,
    "elon_musk":0.85, "vitalik":0.85, "bezos":0.85,
    "food":0.8, "wagmi_gm":0.8, "art_paint":0.8, "xi_jinping":0.0,
}
THEME_COMPILED = {
    name: [re.compile(p, re.IGNORECASE | re.UNICODE) for p in patterns]
    for name, patterns in THEME_REGEX.items()
}


def theme_multiplier(name, symbol):
    full = (name or "") + " " + (symbol or "")
    mults = []
    for theme, regexes in THEME_COMPILED.items():
        if any(rgx.search(full) for rgx in regexes):
            mults.append(THEME_MULT.get(theme, 1.0))
    if not mults: return 1.0
    m = 1.0
    for x in mults: m *= x
    return min(2.0, max(0.0, m))


def main():
    c = get_client()
    c.command("SET max_memory_usage=15000000000")

    print("Loading dev scores…")
    dev_scores = {}
    for r in csv.DictReader(open(ROOT / "2026-05-01_dev_scores.csv")):
        dev_scores[r["dev_wallet"].lower()] = float(r["composite_score"])
    # Top 500 devs (manageable IN-clause)
    top = sorted(dev_scores.items(), key=lambda x: -x[1])[:500]
    target_devs = {d for d, s in top}
    print(f"  {len(target_devs):,} top-500 devs (min score {top[-1][1]:.4f})")

    # Pull all tokens from these devs + names + events
    print("Pulling tokens from top devs…")
    devs_csv = "','".join(target_devs)
    rows = c.query(f"""
      SELECT b.token_addr, ts.dev_wallet, ts.first_block, ts.migrated,
             tm.name, tm.symbol,
             b.block, b.is_buy, b.quote_in, b.tokens_out, b.log_index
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

    # Group by token, build event list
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
            "qi": int(r[8] or 0),
            "to": int(r[9] or 0),
            "li": int(r[10]),
        })

    # Score each token, simulate entry at multiple blocks
    print(f"\nSimulating entries…")
    results = []
    for tok, td in tokens.items():
        meta = td["meta"]
        events = td["events"]
        dev_score = dev_scores.get(meta["dev"], 0.0)
        theme_mult = theme_multiplier(meta["name"], meta["symbol"])
        score = dev_score * theme_mult
        # Simulate at each entry-block
        sims = {}
        for eb in (3, 5, 10):
            r = simulate(events, eb)
            if r:
                reason, em, exit_mcap, pnl = r
                sims[eb] = {"reason": reason, "em": em, "exit": exit_mcap, "pnl": pnl}
        if not sims: continue
        results.append({
            "token": tok,
            "dev_score": dev_score,
            "theme_mult": theme_mult,
            "score": score,
            "migrated": meta["migrated"],
            **{f"em_b{eb}": sims[eb]["em"] if eb in sims else None for eb in (3,5,10)},
            **{f"pnl_b{eb}": sims[eb]["pnl"] if eb in sims else None for eb in (3,5,10)},
            **{f"reason_b{eb}": sims[eb]["reason"] if eb in sims else None for eb in (3,5,10)},
        })
    print(f"  {len(results):,} tokens with at least one valid sim")

    # Threshold by score: top 1%, 5%, 10%, 25%, 50%, 100%
    results_sorted = sorted(results, key=lambda x: -x["score"])
    print(f"\n=== Realized P&L: entry block 3 vs 5 vs 10 (size 0.03 BNB) ===")
    print(f"{'pct':>5} {'n':>7} | {'b3 total':>11} {'b3/trd':>7} {'b3 win%':>8} | "
          f"{'b5 total':>11} {'b5/trd':>7} {'b5 win%':>8} | "
          f"{'b10 total':>12} {'b10/trd':>8} {'b10 win%':>9}")
    for pct in (1, 5, 10, 25, 50, 100):
        n = max(1, int(len(results_sorted) * pct / 100))
        slc = results_sorted[:n]
        for eb in (3, 5, 10):
            sub = [r for r in slc if r[f"pnl_b{eb}"] is not None]
            tot = sum(r[f"pnl_b{eb}"] for r in sub)
            avg = tot / max(1, len(sub))
            wins = sum(1 for r in sub if r[f"pnl_b{eb}"] > 0)
            wp = 100 * wins / max(1, len(sub))
            if eb == 3:
                row = f"{pct:>4}% {n:>7,} | {tot:>+11,.0f} {avg:>+7.2f} {wp:>7.1f}%"
            elif eb == 5:
                row += f" | {tot:>+11,.0f} {avg:>+7.2f} {wp:>7.1f}%"
            else:
                row += f" | {tot:>+12,.0f} {avg:>+8.2f} {wp:>8.1f}%"
        print(row)

    # Entry mcap distribution comparison (top 1%)
    print(f"\n=== Entry mcap distribution (top 1% by score) ===")
    n = max(1, int(len(results_sorted) * 0.01))
    slc = results_sorted[:n]
    def quant(xs, q):
        s = sorted(xs)
        return s[int(q*(len(s)-1))] if s else 0
    for eb in (3, 5, 10):
        ems = [r[f"em_b{eb}"] for r in slc if r[f"em_b{eb}"]]
        print(f"  block {eb:>2}: n={len(ems):>5}  "
              f"p25=${quant(ems,0.25):>8,.0f}  p50=${quant(ems,0.50):>8,.0f}  "
              f"p75=${quant(ems,0.75):>8,.0f}  p90=${quant(ems,0.90):>8,.0f}")

    # Save
    out_csv = ROOT / "2026-05-01_entry_block_compare.csv"
    with open(out_csv, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(results[0].keys()))
        w.writeheader()
        w.writerows(results)
    print(f"\nSaved {out_csv}")


if __name__ == "__main__":
    main()
