#!/usr/bin/env python3
"""
track4_dev_fingerprint.py — cluster devs by signature, find clusters with edge.

Per-dev features:
  - n_tokens                  : total launches
  - migration_rate            : fraction graduated
  - avg_pump_factor_b3        : mean mcap pump by block 3
  - avg_kols_attracted_b3     : mean KOL attract count
  - kol_attract_rate          : fraction of tokens with any KOL by b3
  - smart_sniper_attract_rate : fraction with any smart-sniper (Track 2 set) by b3
  - theme_dominance           : top theme tag among their tokens
  - top_active_hour_jst       : peak token-creation hour
  - days_active               : range between first and last token
  - tokens_per_day            : creation cadence

Then classify devs into tiers:
  - ALPHA   : mig_rate ≥ 5%  AND  kol_attract_rate ≥ 40%
  - SOLID   : mig_rate ≥ 1%  AND  kol_attract_rate ≥ 25%
  - VOLUME  : n_tokens ≥ 100  AND  mig_rate < 0.5%  (spam-leaning)
  - DUST    : n_tokens < 5   AND  mig_rate = 0
  - OTHER

Output: dev tier table + per-dev CSV.
"""
import csv, sys, time
from pathlib import Path
from collections import defaultdict

sys.path.insert(0, "/home/kyi/LuminaV2/onchain/launchpad-snipe/tools")
from db import get_client

OUT_CSV = Path("/home/kyi/LuminaV2/onchain/research/2026-05-14_track4_dev_fingerprint.csv")
OUT_MD  = Path("/home/kyi/LuminaV2/onchain/research/2026-05-14_track4_dev_fingerprint.md")


def main():
    c = get_client()
    c.command("SET max_memory_usage=10000000000")

    print("[1/3] Computing per-dev features…")
    t0 = time.time()
    rows = c.query("""
        SELECT
            t.dev_wallet,
            count(DISTINCT t.token_addr)                  AS n_tokens,
            sumIf(1, f.is_mig = 1) / count()              AS mig_rate,
            sumIf(1, f.has_kol_b3 = 1) / count()          AS kol_attract_rate,
            avg(f.curated_kols_b3)                        AS avg_kols_b3,
            avg(f.pump_b3)                                AS avg_pump_b3,
            avg(f.holders_b30)                            AS avg_holders_b30,
            sumIf(1, t.dev_wallet IN (SELECT dev_wallet FROM _spam_devs))
                / count()                                  AS spam_flag,
            min(t.create_block)                           AS first_block,
            max(t.create_block)                           AS last_block
        FROM tokens t
        INNER JOIN features_mig f ON f.token_addr = t.token_addr
        GROUP BY t.dev_wallet
        HAVING n_tokens >= 3
    """).result_rows
    print(f"  {len(rows):,} devs with ≥3 tokens ({time.time()-t0:.0f}s)")

    print("[2/3] Adding smart-sniper attract rate…")
    t1 = time.time()
    # For each dev, what % of their tokens had a Track 2 smart-sniper in block 0-5?
    ss_rows = c.query("""
        SELECT
            t.dev_wallet,
            countDistinctIf(t.token_addr,
                tb.buyer IN (SELECT wallet FROM _smart_snipers)
                AND tb.is_buy = 1
                AND tb.block - t.create_block <= 5
            ) / count(DISTINCT t.token_addr) AS smart_sniper_attract_rate
        FROM tokens t
        LEFT JOIN token_buyers tb
            ON tb.token_addr = t.token_addr
            AND tb.block - t.create_block BETWEEN 0 AND 5
        GROUP BY t.dev_wallet
        HAVING count(DISTINCT t.token_addr) >= 3
    """).result_rows
    ss_map = {r[0]: float(r[1] or 0) for r in ss_rows}
    print(f"  {len(ss_map):,} devs with smart-sniper rate ({time.time()-t1:.0f}s)")

    print("[3/3] Classifying tiers + writing output…")
    devs = []
    for r in rows:
        (dev, n, mig, ka, akols, apump, ah, spam, fb, lb) = r
        if spam > 0.5:  # actually a spam dev
            tier = "SPAM"
        elif mig >= 0.05 and ka >= 0.40:
            tier = "ALPHA"
        elif mig >= 0.01 and ka >= 0.25:
            tier = "SOLID"
        elif mig >= 0.005:
            tier = "PROVEN"
        elif n >= 100 and mig < 0.005:
            tier = "VOLUME_SPAM"
        elif n < 5 and mig == 0:
            tier = "DUST"
        else:
            tier = "OTHER"
        devs.append({
            "dev": dev, "n_tokens": int(n), "mig_rate": float(mig),
            "kol_attract_rate": float(ka), "avg_kols_b3": float(akols or 0),
            "avg_pump_b3": float(apump or 1.0), "avg_holders_b30": float(ah or 0),
            "spam_flag": float(spam), "first_block": int(fb), "last_block": int(lb),
            "smart_sniper_rate": ss_map.get(dev, 0.0),
            "tier": tier,
        })

    # Write CSV
    devs.sort(key=lambda d: -d["mig_rate"])
    with open(OUT_CSV, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(devs[0].keys()))
        w.writeheader()
        w.writerows(devs)

    # Tier summary
    by_tier = defaultdict(lambda: {"n_devs": 0, "n_tokens": 0,
                                     "sum_mig": 0, "sum_ka": 0,
                                     "sum_ssr": 0})
    for d in devs:
        s = by_tier[d["tier"]]
        s["n_devs"] += 1
        s["n_tokens"] += d["n_tokens"]
        s["sum_mig"] += d["mig_rate"] * d["n_tokens"]
        s["sum_ka"] += d["kol_attract_rate"] * d["n_tokens"]
        s["sum_ssr"] += d["smart_sniper_rate"] * d["n_tokens"]

    md = ["# Track 4: Dev fingerprint clustering — 2026-05-14\n"]
    md.append(f"Sample: {len(devs):,} devs with ≥3 tokens.\n")
    md.append("## Tier definitions\n")
    md.append("- **ALPHA**: migration ≥ 5% AND KOL attract ≥ 40% (rare, high-quality)")
    md.append("- **SOLID**: migration ≥ 1% AND KOL attract ≥ 25%")
    md.append("- **PROVEN**: migration ≥ 0.5%")
    md.append("- **VOLUME_SPAM**: n_tokens ≥ 100 AND migration < 0.5% (factory spam)")
    md.append("- **DUST**: n_tokens < 5 AND migration = 0")
    md.append("- **SPAM**: in _spam_devs blacklist (Track from earlier)")
    md.append("- **OTHER**: everything else\n")
    md.append("## Tier summary\n")
    md.append("| Tier | # Devs | # Tokens | Token-weighted mig | KOL attract | Smart-sniper attract |")
    md.append("|---|---|---|---|---|---|")
    for tier in ["ALPHA", "SOLID", "PROVEN", "VOLUME_SPAM", "DUST", "SPAM", "OTHER"]:
        s = by_tier[tier]
        if s["n_devs"] == 0: continue
        avg_mig = s["sum_mig"] / max(1, s["n_tokens"])
        avg_ka = s["sum_ka"] / max(1, s["n_tokens"])
        avg_ssr = s["sum_ssr"] / max(1, s["n_tokens"])
        md.append(f"| {tier} | {s['n_devs']:,} | {s['n_tokens']:,} | "
                  f"{100*avg_mig:.2f}% | {100*avg_ka:.1f}% | {100*avg_ssr:.1f}% |")

    md.append("\n## Top 30 ALPHA devs (by mig rate)\n")
    md.append("| Rank | Dev | Tokens | Mig % | KOL attract | Smart-sniper attract |")
    md.append("|---|---|---|---|---|---|")
    alphas = [d for d in devs if d["tier"] == "ALPHA"][:30]
    for i, d in enumerate(alphas, 1):
        md.append(f"| {i} | `{d['dev'][:14]}…` | {d['n_tokens']} | "
                  f"{100*d['mig_rate']:.1f}% | {100*d['kol_attract_rate']:.1f}% | "
                  f"{100*d['smart_sniper_rate']:.1f}% |")
    md.append("")

    md.append("## Top 30 SOLID devs\n")
    md.append("| Rank | Dev | Tokens | Mig % | KOL attract | Smart-sniper attract |")
    md.append("|---|---|---|---|---|---|")
    solids = [d for d in devs if d["tier"] == "SOLID"][:30]
    for i, d in enumerate(solids, 1):
        md.append(f"| {i} | `{d['dev'][:14]}…` | {d['n_tokens']} | "
                  f"{100*d['mig_rate']:.1f}% | {100*d['kol_attract_rate']:.1f}% | "
                  f"{100*d['smart_sniper_rate']:.1f}% |")

    md.append("\n## Application\n")
    md.append("- **ALPHA**: snipe immediately on token creation. Highest signal.")
    md.append("- **SOLID**: require 1+ secondary signal (KOL pre-buy OR fast fill OR theme).")
    md.append("- **PROVEN**: tier filter only, require strong scorer score.")
    md.append("- **VOLUME_SPAM / DUST / SPAM**: hard skip.")
    md.append("- **OTHER**: ignore unless score is very high.")

    # Save to CH for downstream use
    c.command("DROP TABLE IF EXISTS _dev_tiers")
    c.command("""
        CREATE TABLE _dev_tiers (dev_wallet String, tier LowCardinality(String),
                                  n_tokens UInt32, mig_rate Float32,
                                  kol_attract_rate Float32, smart_sniper_rate Float32)
        ENGINE=MergeTree ORDER BY dev_wallet
    """)
    chunks = []
    for d in devs:
        chunks.append((d["dev"], d["tier"], d["n_tokens"],
                       d["mig_rate"], d["kol_attract_rate"], d["smart_sniper_rate"]))
    c.insert("_dev_tiers", chunks,
             column_names=["dev_wallet","tier","n_tokens","mig_rate",
                           "kol_attract_rate","smart_sniper_rate"])

    OUT_MD.write_text("\n".join(md))
    print(f"\nMD: {OUT_MD}")
    print(f"CSV: {OUT_CSV}")
    print(f"CH:  lumina._dev_tiers (per-dev tier + features)")

    print("\n=== Tier distribution ===")
    for tier in ["ALPHA", "SOLID", "PROVEN", "VOLUME_SPAM", "DUST", "SPAM", "OTHER"]:
        s = by_tier[tier]
        if s["n_devs"] == 0: continue
        print(f"  {tier:<14}  {s['n_devs']:>6,} devs  {s['n_tokens']:>8,} tokens")


if __name__ == "__main__":
    main()
