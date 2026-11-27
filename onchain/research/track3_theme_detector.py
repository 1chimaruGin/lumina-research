#!/usr/bin/env python3
"""
track3_theme_detector.py — keyword-cluster token names and rank by edge.

Goal: identify themes (memecoin categories) that consistently produce
winners. If "BNB", "CZ", "China" themes pump more often than random,
we can pre-filter by name keyword.

Categories (English + Chinese keywords):
  BNB_ECOSYSTEM   : BNB, Binance, CZ, Heiyi, 币安, 何一
  CHINA_POLITICAL : China, Chinese, 中国, Xi, Mao, 习近平, CCP
  CRYPTO_CULTURE  : 4meme, four.meme, Sol, Eth, pump, moon, gem, snipe
  ANIMAL          : dog, doge, cat, pepe, frog, ape, monkey, shiba, inu, 狗
  MAGA_TRUMP      : Trump, MAGA, Maga, biden
  FREEDOM_MONEY   : freedom, liberty, FOM
  CULTURE_ZH      : 金狗, 狗, 财神, 福, 龙, 蜂蜜, 微博
  MEME_GENERAL    : doge, pepe, wojak, chad, gigachad
  SPAM_INDICATORS : URL, http, .com, t.me, telegram

Outputs:
  research/2026-05-14_track3_themes.csv  (per-token theme tags)
  research/2026-05-14_track3_themes.md   (per-theme win rate + EV)
"""
import csv, sys, time, re
from pathlib import Path
from collections import defaultdict

sys.path.insert(0, "/home/kyi/LuminaV2/onchain/launchpad-snipe/tools")
from db import get_client

OUT_CSV = Path("/home/kyi/LuminaV2/onchain/research/2026-05-14_track3_themes.csv")
OUT_MD  = Path("/home/kyi/LuminaV2/onchain/research/2026-05-14_track3_themes.md")


THEMES = {
    "BNB_ECOSYSTEM": [
        "bnb", "binance", "cz", "heiyi", "ceo", "币安", "何一",
        "yzy", "binanci"
    ],
    "CHINA_POLITICAL": [
        "china", "chinese", "中国", "xi", "习", "mao", "毛", "ccp", "tianan",
        "communist", "中共"
    ],
    "ASIAN_CULTURE_ZH": [
        "金狗", "财神", "福", "龙", "蜂蜜", "微博", "中国", "金", "财", "龙",
        "猪", "鸡", "凤", "兔", "鼠", "蛇", "马", "羊", "猴", "狗"
    ],
    "ANIMAL_CRYPTO": [
        "dog", "doge", "cat", "pepe", "frog", "ape", "monkey", "shiba",
        "inu", "hamster", "bird"
    ],
    "MAGA_TRUMP": [
        "trump", "maga", "biden", "harris", "kamala", "rfk"
    ],
    "FREEDOM_MONEY": [
        "freedom", "liberty", "free", "money", "rich", "wealth", "$"
    ],
    "MEME_CHAR": [
        "wojak", "chad", "gigachad", "based", "kek", "rare", "ngmi", "wagmi"
    ],
    "SPAM_URL": [
        "http", "www", ".com", ".io", ".xyz", "t.me", "telegram", "link",
        "://"
    ],
    "AI_TECH": [
        "ai", "agent", "neural", "gpt", "llm", "chatgpt", "claude", "openai"
    ],
    "NUMBERS_LOTTERY": [
        "1000x", "100x", "lottery", "rocket", "gem", "moon", "x"
    ],
    "EXCHANGE_LISTING": [
        "binance listing", "list", "spot", "launchpad", "launchpool",
        "labs"
    ],
}


def classify(name, symbol):
    """Return list of theme tags this token matches."""
    text = (name + " " + symbol).lower()
    tags = []
    for theme, keywords in THEMES.items():
        for kw in keywords:
            if kw.lower() in text:
                tags.append(theme)
                break
    return tags


def main():
    c = get_client()
    c.command("SET max_memory_usage=10000000000")

    print("[1/3] Loading tokens + outcomes from features_mig + token_metadata…")
    t0 = time.time()
    rows = c.query("""
        SELECT
            tm.token_addr, tm.name, tm.symbol,
            t.dev_wallet, f.tier, f.is_mig, f.holders_b30,
            f.curated_kols_b3, f.has_kol_b3, f.pump_b3
        FROM token_metadata tm
        INNER JOIN features_mig f ON f.token_addr = tm.token_addr
        INNER JOIN tokens t ON t.token_addr = tm.token_addr
        WHERE tm.name != ''
    """).result_rows
    print(f"  {len(rows):,} tokens with names ({time.time()-t0:.0f}s)")

    print("[2/3] Classifying themes…")
    by_theme = defaultdict(lambda: {"n": 0, "n_mig": 0, "n_kol": 0,
                                     "pump_factors": [], "holders": []})
    untagged = 0
    multi_tagged = 0
    classified = []
    for r in rows:
        (tok, nm, sym, dev, tier, is_mig, h30, ck3, hk3, pump3) = r
        tags = classify(nm or "", sym or "")
        if not tags:
            untagged += 1
        elif len(tags) > 1:
            multi_tagged += 1
        classified.append({
            "token": tok, "name": (nm or "")[:30], "symbol": (sym or "")[:10],
            "tags": tags, "is_mig": int(is_mig or 0),
            "has_kol_b3": int(hk3 or 0),
            "curated_kols_b3": int(ck3 or 0),
            "pump_b3": float(pump3 or 1.0),
            "holders_b30": int(h30 or 0),
        })
        for t in tags:
            s = by_theme[t]
            s["n"] += 1
            s["n_mig"] += int(is_mig or 0)
            s["n_kol"] += int(hk3 or 0)
            s["pump_factors"].append(float(pump3 or 1.0))
            s["holders"].append(int(h30 or 0))

    print(f"  Classified: {len(classified):,}  Untagged: {untagged:,}  "
          f"Multi-tagged: {multi_tagged:,}")

    # Baseline rates
    overall_mig = sum(c["is_mig"] for c in classified) / len(classified)
    overall_kol = sum(c["has_kol_b3"] for c in classified) / len(classified)
    print(f"\n  Overall migration rate: {100*overall_mig:.2f}%")
    print(f"  Overall has_kol_b3 rate: {100*overall_kol:.2f}%")

    print("\n[3/3] Theme rankings…")
    md = ["# Track 3: Theme detector — 2026-05-14\n"]
    md.append(f"Sample: {len(classified):,} tokens with names.")
    md.append(f"Baseline: {100*overall_mig:.2f}% migration rate, "
              f"{100*overall_kol:.2f}% has_kol_b3 rate\n")
    md.append("## Theme rankings\n")
    md.append("| Theme | Tokens | Mig % | Mig lift | KOL % | KOL lift | "
              "Avg pump_b3 | Median holders b30 |")
    md.append("|---|---|---|---|---|---|---|---|")

    theme_stats = []
    for theme, s in by_theme.items():
        if s["n"] < 50: continue  # filter low-sample themes
        mig_rate = s["n_mig"] / s["n"]
        kol_rate = s["n_kol"] / s["n"]
        avg_pump = sum(s["pump_factors"]) / s["n"]
        sorted_h = sorted(s["holders"])
        median_h = sorted_h[len(sorted_h)//2] if sorted_h else 0
        mig_lift = mig_rate / max(overall_mig, 1e-9)
        kol_lift = kol_rate / max(overall_kol, 1e-9)
        theme_stats.append({
            "theme": theme, "n": s["n"], "mig_pct": 100*mig_rate,
            "mig_lift": mig_lift, "kol_pct": 100*kol_rate,
            "kol_lift": kol_lift, "avg_pump": avg_pump, "median_h": median_h,
        })
    theme_stats.sort(key=lambda x: -x["mig_lift"])
    for s in theme_stats:
        lift_marker = "🔥" if s["mig_lift"] > 1.5 else ("📉" if s["mig_lift"] < 0.7 else "")
        md.append(f"| {s['theme']} {lift_marker} | {s['n']:,} | "
                  f"{s['mig_pct']:.2f}% | **{s['mig_lift']:.2f}×** | "
                  f"{s['kol_pct']:.2f}% | {s['kol_lift']:.2f}× | "
                  f"{s['avg_pump']:.2f} | {s['median_h']} |")

    md.append("\n## Per-token CSV\n")
    md.append(f"See `{OUT_CSV.name}` for full per-token theme assignments.\n")

    md.append("## Reading\n")
    md.append("- **Mig lift > 1.5×**: theme is significantly enriched for tokens "
              "that graduated to PCS (a positive outcome).")
    md.append("- **Mig lift < 0.7×**: theme is a graveyard.")
    md.append("- **KOL lift**: how much more likely tokens of this theme are to "
              "attract a named KOL early.")
    md.append("\nApplication: add theme tag as feature in launchpad scorer.")

    OUT_MD.write_text("\n".join(md))

    # Write per-token CSV
    with open(OUT_CSV, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["token","name","symbol","tags","is_mig","has_kol_b3",
                    "curated_kols_b3","pump_b3","holders_b30"])
        for r in classified:
            w.writerow([r["token"], r["name"], r["symbol"], "|".join(r["tags"]),
                        r["is_mig"], r["has_kol_b3"], r["curated_kols_b3"],
                        f"{r['pump_b3']:.3f}", r["holders_b30"]])

    print(f"MD: {OUT_MD}")
    print(f"CSV: {OUT_CSV}")
    print("\n=== Theme leaderboard (by migration-lift) ===")
    for s in theme_stats[:10]:
        print(f"  {s['theme']:<22} n={s['n']:>6,}  mig={s['mig_pct']:>5.2f}%  "
              f"lift={s['mig_lift']:>5.2f}×  kol_lift={s['kol_lift']:>5.2f}×")


if __name__ == "__main__":
    main()
