"""
validate_score_full.py — full-population validation of (dev × theme) score.

Tier 1: score every fourmeme token, bin by outcome, compute lift curve + AUC.
Tier 2: temporal split (train/val/test) to detect drift.

Output:
  research/2026-05-01_validation_lift.csv     bucket × score-decile
  research/2026-05-01_validation_auc.json     AUC + lift numbers (machine-readable)
  research/2026-05-01_validation_findings.md  human report
"""
import csv, json, math, sys
from collections import defaultdict
from pathlib import Path
sys.path.insert(0, "/home/kyi/LuminaV2/onchain/launchpad-snipe/tools")
from db import get_client

ROOT = Path("/home/kyi/LuminaV2/onchain/research")
OUT = ROOT


def auc(pos_scores, neg_scores):
    """Compute ROC AUC by Mann-Whitney U / (n_pos * n_neg)."""
    if not pos_scores or not neg_scores: return 0.5
    all_scored = [(s, 1) for s in pos_scores] + [(s, 0) for s in neg_scores]
    all_scored.sort()
    rank_sum_pos = 0.0
    n = len(all_scored)
    i = 0
    while i < n:
        j = i
        while j < n and all_scored[j][0] == all_scored[i][0]:
            j += 1
        avg_rank = (i + j + 1) / 2  # 1-based ranks averaged on ties
        for k in range(i, j):
            if all_scored[k][1] == 1:
                rank_sum_pos += avg_rank
        i = j
    n_pos = len(pos_scores); n_neg = len(neg_scores)
    U = rank_sum_pos - n_pos * (n_pos + 1) / 2
    return U / (n_pos * n_neg)


def quantile(xs, q):
    if not xs: return 0
    s = sorted(xs)
    return s[int(q * (len(s) - 1))]


def main():
    c = get_client()
    c.command("SET max_memory_usage=15000000000")

    print("Loading dev scores from CSV…")
    dev_scores = {}
    for r in csv.DictReader(open(ROOT / "2026-05-01_dev_scores.csv")):
        dev_scores[r["dev_wallet"].lower()] = float(r["composite_score"])
    print(f"  {len(dev_scores):,} devs")

    print("Loading theme weights…")
    # Tier-based theme multipliers from research/2026-05-01_themes_v2_findings.md
    THEME_MULT = {
        # Tier S (1.5×)
        "cz_4": 1.5, "floki": 1.5,
        # Tier A (1.3-1.4×)
        "china_general": 1.4, "cz_general": 1.4,
        "trump": 1.3, "asteroid_meteor": 1.3, "cz_freedom_of_money": 1.3,
        # Tier B (1.2×)
        "pepe": 1.2, "moutai": 1.2, "pokemon": 1.15, "tiger": 1.15,
        "edgy_explicit": 1.15, "bonk_wif": 1.2,
        "ghibli": 1.2, "kungfu_wuxia": 1.2, "shiba": 1.2,
        "deepseek": 1.2, "kpop": 1.2,
        # Neutral (1.0×) — implicit
        # Penalties
        "bnb_season": 0.7, "ai_buzz": 0.85,
        "weibo": 0.85, "douyin_china": 0.85,
        "elon_musk": 0.85, "vitalik": 0.85, "bezos": 0.85,
        "food": 0.8, "wagmi_gm": 0.8, "art_paint": 0.8,
        "xi_jinping": 0.0,
    }
    # Compile patterns once
    import re
    THEME_REGEXES = {
        "cz_4": [r"4444", r"四四四"],
        "floki": [r"\bfloki\b"],
        "china_general": [r"china", r"chinese", r"中国", r"中華", r"中华"],
        "cz_general": [r"\bcz\b", r"changpeng", r"赵长鹏", r"赵长平"],
        "trump": [r"trump", r"特朗普", r"\bdonald\b"],
        "asteroid_meteor": [r"asteroid", r"meteor", r"小行星", r"陨石"],
        "cz_freedom_of_money": [r"freedom\s*of\s*money", r"财富自由", r"金融自由"],
        "pepe": [r"\bpepe\b"],
        "moutai": [r"moutai", r"茅台"],
        "pokemon": [r"pokemon", r"pikachu"],
        "tiger": [r"\btiger\b", r"老虎"],
        "edgy_explicit": [r"\bf[u\*]ck\b", r"\bsex\b", r"\bporn\b"],
        "bonk_wif": [r"\bbonk\b", r"\bwif\b", r"dogwifhat"],
        "ghibli": [r"ghibli", r"totoro", r"chihiro"],
        "kungfu_wuxia": [r"kungfu", r"功夫", r"武侠"],
        "shiba": [r"\bshib", r"shiba"],
        "deepseek": [r"deepseek", r"deep\s*seek"],
        "kpop": [r"\bbts\b", r"blackpink", r"kpop"],
        "bnb_season": [r"bnb\s*season", r"bsc\s*spring", r"bsc\s*memecoin"],
        "ai_buzz": [r"\bai\b", r"openai", r"claude", r"gemini"],
        "weibo": [r"weibo", r"微博"],
        "douyin_china": [r"douyin", r"抖音", r"小红书"],
        "elon_musk": [r"elon", r"musk", r"spacex", r"tesla"],
        "vitalik": [r"vitalik"],
        "bezos": [r"bezos"],
        "food": [r"\bfood\b", r"\bpizza\b", r"\bsushi\b"],
        "wagmi_gm": [r"wagmi", r"\bgm\b", r"\bngmi\b"],
        "art_paint": [r"\bart\b", r"paint"],
        "xi_jinping": [r"xi\s*jinping", r"习近平"],
    }
    THEME_COMPILED = {
        name: [re.compile(p, re.IGNORECASE | re.UNICODE) for p in pats]
        for name, pats in THEME_REGEXES.items()
    }

    def theme_multiplier(name, symbol):
        full = (name or "") + " " + (symbol or "")
        mults = []
        for theme, regexes in THEME_COMPILED.items():
            if any(rgx.search(full) for rgx in regexes):
                mults.append(THEME_MULT.get(theme, 1.0))
        if not mults: return 1.0
        # Multiply all matching, capped to avoid runaway
        m = 1.0
        for x in mults: m *= x
        return min(2.0, max(0.0, m))

    # Pull all tokens with metadata + outcome
    print("Pulling tokens with outcomes…")
    rows = c.query("""
      SELECT ts.token_addr, ts.dev_wallet, ts.first_block, ts.migrated,
             tm.name, tm.symbol,
             coalesce(p.peak, 0) AS peak_60s,
             e.entry_mcap
      FROM lumina.token_summary ts
      LEFT JOIN lumina.token_metadata tm ON ts.token_addr = tm.token_addr
      LEFT JOIN (
        SELECT b.token_addr,
               max(if(b.block - ts2.first_block <= 134,
                      (b.quote_in/b.tokens_out)*1e9*640, 0)) AS peak
        FROM lumina.token_buyers b
        INNER JOIN lumina.token_summary ts2 ON b.token_addr = ts2.token_addr
        WHERE ts2.launchpad = 'fourmeme' AND b.tokens_out > 0
          AND b.block - ts2.first_block BETWEEN 0 AND 200
          AND (b.quote_in/b.tokens_out)*1e9*640 BETWEEN 500 AND 100000
        GROUP BY b.token_addr
      ) p ON ts.token_addr = p.token_addr
      LEFT JOIN (
        SELECT token_addr, avgIf(em, rn=1) AS entry_mcap FROM (
          SELECT b.token_addr, (b.quote_in/b.tokens_out)*1e9*640 AS em,
                 row_number() OVER (PARTITION BY b.token_addr ORDER BY b.block, b.log_index) AS rn
          FROM lumina.token_buyers b
          INNER JOIN lumina.token_summary ts3 ON b.token_addr = ts3.token_addr
          WHERE ts3.launchpad='fourmeme' AND b.is_buy=1
                AND b.buyer != ts3.dev_wallet AND b.tokens_out > 0
        )
        GROUP BY token_addr
        HAVING entry_mcap BETWEEN 500 AND 50000
      ) e ON ts.token_addr = e.token_addr
      WHERE ts.launchpad = 'fourmeme'
    """).result_rows
    print(f"  {len(rows):,} tokens")

    # Score each token
    print("Scoring tokens…")
    scored = []
    n_skipped = 0
    for r in rows:
        tok, dev, first_blk, migrated, name, sym, peak, entry = r
        dev = (dev or "").lower()
        entry = float(entry or 0)
        peak = float(peak or 0)
        if entry <= 0 or peak <= 0:
            n_skipped += 1
            continue
        peak_x = peak / entry
        dev_score = dev_scores.get(dev, 0.0)
        theme_mult = theme_multiplier(name, sym)
        score = dev_score * theme_mult
        scored.append({
            "token": tok, "dev": dev, "first_block": int(first_blk),
            "migrated": int(migrated or 0),
            "entry_mcap": entry, "peak_60s": peak,
            "peak_x": peak_x,
            "dev_score": dev_score, "theme_mult": theme_mult,
            "score": score,
        })
    print(f"  scored {len(scored):,} (skipped {n_skipped:,} with no entry/peak)")

    # === Tier 1: full-population analysis ===
    # Bucket by outcome
    def bucket(t):
        px = t["peak_x"]
        if t["migrated"]: return "MIGRATED"
        if px < 1.3:   return "RUG_FLAT"
        if px < 2.0:   return "MILD"
        if px < 5.0:   return "WIN"
        if px < 10.0:  return "BIG_WIN"
        return "HUGE_WIN"
    for t in scored: t["bucket"] = bucket(t)

    # Distribution by bucket
    by_bucket = defaultdict(list)
    for t in scored: by_bucket[t["bucket"]].append(t["score"])

    print(f"\n=== Tier 1: outcome distribution + score per bucket ===")
    print(f"{'bucket':<12} {'n':>8} {'pct':>6} {'avg_score':>11} "
          f"{'p25':>9} {'p50':>9} {'p75':>9} {'p90':>9}")
    n_all = len(scored)
    for b in ["MIGRATED","HUGE_WIN","BIG_WIN","WIN","MILD","RUG_FLAT"]:
        scores = by_bucket.get(b, [])
        if not scores: continue
        n = len(scores); avg = sum(scores)/n
        print(f"{b:<12} {n:>8,} {100*n/n_all:>5.2f}% "
              f"{avg:>11.4f} {quantile(scores,0.25):>9.4f} "
              f"{quantile(scores,0.50):>9.4f} {quantile(scores,0.75):>9.4f} "
              f"{quantile(scores,0.90):>9.4f}")

    # AUC: WIN+ tokens vs RUG_FLAT
    pos_scores = [t["score"] for t in scored if t["bucket"] in ("WIN","BIG_WIN","HUGE_WIN","MIGRATED")]
    neg_scores = [t["score"] for t in scored if t["bucket"] == "RUG_FLAT"]
    print(f"\nAUC (WIN+ vs RUG_FLAT): n_pos={len(pos_scores):,} n_neg={len(neg_scores):,}")
    auc_overall = auc(pos_scores[:50000], neg_scores[:50000])  # cap for runtime
    print(f"  AUC = {auc_overall:.4f}  ({'real signal' if auc_overall>0.55 else 'weak/no signal'})")

    # Migrated vs not
    pos_m = [t["score"] for t in scored if t["migrated"] == 1]
    neg_m = [t["score"] for t in scored if t["migrated"] == 0]
    auc_mig = auc(pos_m, neg_m[:200000])
    print(f"  AUC (migrated vs not) = {auc_mig:.4f}")

    # 5x+ vs not
    pos_5x = [t["score"] for t in scored if t["peak_x"] >= 5]
    neg_5x = [t["score"] for t in scored if t["peak_x"] < 1.3]
    auc_5x = auc(pos_5x, neg_5x[:200000])
    print(f"  AUC (≥5× pump vs RUG)  = {auc_5x:.4f}")

    # Lift curve: score deciles → outcome rate
    scored_sorted = sorted(scored, key=lambda x: -x["score"])
    n_per_decile = len(scored_sorted) // 10
    print(f"\n=== Tier 1: lift curve (top X% by score → outcome rates) ===")
    print(f"{'top_pct':>8} {'n':>9} {'mig%':>7} {'≥2×%':>7} {'≥5×%':>7} {'≥10×%':>7}")
    for d in [1, 5, 10, 20, 50, 100]:
        n = max(1, int(len(scored_sorted) * d / 100))
        slc = scored_sorted[:n]
        mig = sum(1 for t in slc if t["migrated"])
        n2x = sum(1 for t in slc if t["peak_x"] >= 2)
        n5x = sum(1 for t in slc if t["peak_x"] >= 5)
        n10x = sum(1 for t in slc if t["peak_x"] >= 10)
        print(f"{d:>7}% {n:>9,} {100*mig/n:>6.2f}% "
              f"{100*n2x/n:>6.2f}% {100*n5x/n:>6.2f}% {100*n10x/n:>6.2f}%")

    # Compare top-1% vs random-1% (mig and 5x)
    n1 = int(len(scored_sorted) * 0.01)
    top1 = scored_sorted[:n1]
    import random
    random.seed(42)
    rand1 = random.sample(scored, n1)
    mig_top = sum(1 for t in top1 if t["migrated"]) / n1
    mig_rand = sum(1 for t in rand1 if t["migrated"]) / n1
    p5x_top = sum(1 for t in top1 if t["peak_x"] >= 5) / n1
    p5x_rand = sum(1 for t in rand1 if t["peak_x"] >= 5) / n1
    print(f"\nTop-1% vs Random-1%:")
    print(f"  migration: {100*mig_top:.2f}% vs {100*mig_rand:.2f}%  (lift {mig_top/max(mig_rand,1e-9):.1f}×)")
    print(f"  ≥5× pump:  {100*p5x_top:.2f}% vs {100*p5x_rand:.2f}%  (lift {p5x_top/max(p5x_rand,1e-9):.1f}×)")

    # === Tier 2: temporal split ===
    print(f"\n=== Tier 2: temporal split validation ===")
    blocks = sorted(t["first_block"] for t in scored)
    train_cut = blocks[len(blocks) // 3]
    val_cut   = blocks[2 * len(blocks) // 3]
    print(f"Train:  first_block <  {train_cut:,}")
    print(f"Val:    first_block ∈ [{train_cut:,}, {val_cut:,})")
    print(f"Test:   first_block >= {val_cut:,}")

    for split, lo, hi in [("Train", 0, train_cut), ("Val", train_cut, val_cut), ("Test", val_cut, 10**12)]:
        sub = [t for t in scored if lo <= t["first_block"] < hi]
        if not sub: continue
        pos = [t["score"] for t in sub if t["peak_x"] >= 5]
        neg = [t["score"] for t in sub if t["peak_x"] < 1.3]
        if not pos or not neg: continue
        a = auc(pos[:30000], neg[:30000])
        n_top1 = max(1, len(sub) // 100)
        sub_sorted = sorted(sub, key=lambda x: -x["score"])
        top1 = sub_sorted[:n_top1]
        mig = sum(1 for t in top1 if t["migrated"]) / n_top1
        p5x = sum(1 for t in top1 if t["peak_x"] >= 5) / n_top1
        all_mig = sum(1 for t in sub if t["migrated"]) / len(sub)
        all_5x = sum(1 for t in sub if t["peak_x"] >= 5) / len(sub)
        print(f"\n  {split} (n={len(sub):,}):")
        print(f"    AUC ≥5× vs RUG: {a:.4f}")
        print(f"    Top-1% mig:  {100*mig:.2f}% (vs {100*all_mig:.2f}% baseline → {mig/max(all_mig,1e-9):.1f}× lift)")
        print(f"    Top-1% 5×:   {100*p5x:.2f}% (vs {100*all_5x:.2f}% baseline → {p5x/max(all_5x,1e-9):.1f}× lift)")

    # Save artifacts
    out_csv = OUT / "2026-05-01_validation_lift.csv"
    with open(out_csv, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["bucket","n","avg_score","p50_score","p90_score"])
        for b in ["MIGRATED","HUGE_WIN","BIG_WIN","WIN","MILD","RUG_FLAT"]:
            scores = by_bucket.get(b, [])
            if not scores: continue
            w.writerow([b, len(scores), sum(scores)/len(scores),
                        quantile(scores, 0.5), quantile(scores, 0.9)])
    print(f"\nSaved {out_csv}")

    # JSON summary
    summary = {
        "n_total_scored": len(scored),
        "auc_winners_vs_rug": round(auc_overall, 4),
        "auc_migrated": round(auc_mig, 4),
        "auc_5x_vs_rug": round(auc_5x, 4),
        "top_1pct_migration_pct": round(100*mig_top, 4),
        "random_1pct_migration_pct": round(100*mig_rand, 4),
        "top_1pct_5x_pct": round(100*p5x_top, 4),
        "random_1pct_5x_pct": round(100*p5x_rand, 4),
        "lift_migration": round(mig_top/max(mig_rand,1e-9), 2),
        "lift_5x": round(p5x_top/max(p5x_rand,1e-9), 2),
    }
    out_json = OUT / "2026-05-01_validation_auc.json"
    with open(out_json, "w") as f:
        json.dump(summary, f, indent=2)
    print(f"Saved {out_json}")


if __name__ == "__main__":
    main()
