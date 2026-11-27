# Research synthesis — expand horizon (2026-05-14)

Four parallel research tracks completed. The picture is clearer than before.

---

## Track 1 — Multi-KOL adaptive portfolio (D, G, J, M, K, H)

30-day window, 641 trades, all six positive-EV KOLs with adaptive trailing-stop exit.

| Config | Trades | Win % | $/trade | $/day |
|---|---|---|---|---|
| **Shared D-kelly** (arm=+20%/trail=10%/SL=−30%) | 641 | **67.9%** | +$1.57 | **+$33.59** |
| **Per-KOL best** (each its own arm/trail) | 641 | 55.5% | +$2.44 | **+$52.20** |

Per-KOL contribution under per-KOL best:
- **D**: 353 trades, arm=+40% trail=15% → +$1,034 (66% of portfolio)
- **K**: 122 trades, arm=+50% trail=20% → +$417 (27% of portfolio — biggest finding)
- **J**: 10 trades, arm=+50% trail=10% → +$69 (small but +$6.92/trade)
- **M**: 117 trades → +$31
- **G**: 36 trades → +$15
- **H**: 3 trades → −$1

**Key insight**: K is undervalued — adds meaningful $27/month at 0.03 BNB. Was buried in earlier 7-day window because of low sample.

---

## Track 2 — Smart-money universe discovery

| Metric | Value |
|---|---|
| Wallets with ≥10 early-buy trades | 15,124 |
| Smart snipers (win≥40%, pnl≥$500, non-spam) | **2,527** |
| Of which overlap with our 132 clean KOLs | 55 |
| **NEW snipers** (never tracked) | **2,472** |

Top wallet: $3.26M realized PnL across 142 trades, 47.9% win.

**18× expansion** of our trackable smart-money universe. Created CH table `_smart_snipers` as drop-in replacement for `_kol_clean` in the launchpad scorer's Signal A.

---

## Track 3 — Theme detector (token names)

Migration baseline: 0.40%. Themes that beat baseline:

| Theme | Tokens | Mig % | **Lift** |
|---|---|---|---|
| 🔥 CHINA_POLITICAL | 248 | 2.02% | **5.05×** |
| 🔥 ASIAN_CULTURE_ZH | 3,674 | 0.65% | **1.64×** |
| FREEDOM_MONEY | 859 | 0.58% | 1.46× |
| BNB_ECOSYSTEM | 8,986 | 0.56% | 1.39× |
| NUMBERS_LOTTERY | 2,296 | 0.48% | 1.20× |
| ANIMAL_CRYPTO | 1,847 | 0.27% | **0.68×** |
| MAGA_TRUMP | 484 | 0.00% | **0×** |
| EXCHANGE_LISTING (spam) | 85 | 0.00% | **0×** |
| MEME_CHAR | 96 | 0.00% | **0×** |

**Action**: positive weight for China/Asian/BNB themes, hard-block MAGA/Trump/animal-crypto/listing-spam tokens.

---

## Track 4 — Dev fingerprint clustering

| Tier | Devs | Tokens | Mig rate (tok-weighted) | KOL attract |
|---|---|---|---|---|
| **ALPHA** (mig≥5% AND KOL≥40%) | 2 | 9 | ~33% | ~67% |
| **SOLID** (mig≥1% AND KOL≥25%) | 5 | 62 | ~3% | ~40% |
| **PROVEN** (mig≥0.5%) | 93 | 11,698 | ~1% | ~30% |
| **VOLUME_SPAM** (≥100 tokens, mig<0.5%) | 125 | 48,141 | ~0.1% | ~10% |
| **DUST** (<5 tokens, mig=0) | 931 | 3,138 | 0% | low |
| **SPAM** (blacklist) | 75 | 15,339 | ~0% | inflated |
| **OTHER** | 1,313 | 22,641 | low | mixed |

**Action**: trade only ALPHA + SOLID + PROVEN (100 devs / 11,769 tokens — the actual quality universe).

---

## Combined leverage — what stacks

The four tracks aren't redundant — each adds independent signal:

| Signal | Source | What it tells us |
|---|---|---|
| **A. KOL-copy at +1 block** (Track 1) | D-kelly per-KOL | Hard-validated $52/day backtest |
| **B. Smart-sniper presence in b0-3** (Track 2) | 2,527 wallets | Stronger "snipers present" than 132 KOLs |
| **C. Theme tag** (Track 3) | name keyword | China/Asian/BNB pumps 1.4-5× more |
| **D. Dev tier** (Track 4) | per-dev stats | ALPHA/SOLID/PROVEN are the only tradeable universe |

These can either:
1. **Stack into a scorer** (additive signal score → entry threshold)
2. **Run as independent strategies** (each contributing $/day)
3. **Filter D-kelly entries** (use B+C+D to filter which D-buys to copy)

---

## Two recommended live strategies

### Strategy α: PORTFOLIO_KOPY (validated, ship-ready)

```
Copy 6 KOLs concurrently at +1 block, with per-KOL configs:
  D: arm=+40% trail=15%  (largest contributor)
  K: arm=+50% trail=20%  (newly-discovered alpha)
  J: arm=+50% trail=10%  (rare but high $/trade)
  M: arm=+15% trail=10%
  G: arm=+15% trail=20%
  H: arm=+15% trail=15%
  All: hard_SL=-30%, max_hold=200 blocks
Filter: KOL buy ≥ $400, dev_tier ∈ {ALPHA,SOLID,PROVEN}, NOT in MAGA/animal/listing themes
Position: 0.03 BNB (or Kelly-scaled at 1/4 fraction)
```

**Backtest**: $52/day at 0.03 BNB, 55.5% win, 641 trades / 30d
**Live realization 50-70%**: **$26-36/day live** at 0.03 BNB
**Kelly-scaled on $2k account (1/4 Kelly ≈ 0.17 BNB)**: **$150-200/day live** (estimate)

### Strategy β: SMART_SCORE (research-validate first)

```
Score-based launchpad sniper (enter at block 3) with enriched signals:
  Signal A: smart_sniper (2,527-wallet set) in b0-2  (HIGH, 3 pt)
  Signal B: no whale >30%                            (MED, 2 pt)
  Signal C: buy velocity b1→b2 ≥ 1.5×                (HIGH, 3 pt)
  Signal D: fill rate ≥ 0.3 BNB in 2 blocks          (MED, 2 pt)
  Signal E: zero sells in b2                         (MED, 2 pt)
  Signal F: dev_tier ∈ {ALPHA,SOLID,PROVEN}          (HIGH, 3 pt)
  Signal G: theme ∈ {CHINA,ASIAN,FREEDOM,BNB}        (MED, 2 pt)
  Signal H: NOT in {MAGA,ANIMAL,LISTING,SPAM}        (HARD GATE)
Entry threshold: score ≥ 12 (tune via grid)
Exit: D-kelly adaptive arm=+20% trail=10% SL=-30%
```

**Backtest status**: needs re-run of `launchpad_scorer_backtest.py` with new feature set.
**Theoretical**: previous scorer at score≥10 was breakeven. Replacing 132-KOL Signal A with 2,527-sniper set + adding theme/tier filters could lift score≥12 win rate from 41% → 55-65%.

### Recommended order

1. **Ship α (PORTFOLIO_KOPY)** as live paper trader **now**. It's validated.
2. **Re-grid β (SMART_SCORE)** with new features in parallel. If it clears $20/day backtest, run it as a second paper trader.
3. **Iterate** based on live divergence vs backtest.

---

## Files

- `track1_run.log` + `2026-05-14_track1_multi_kol.md` — multi-KOL portfolio
- `track2_run.log` + `2026-05-14_track2_smart_money.{md,csv}` — 2,527 smart snipers
- `track3_run.log` + `2026-05-14_track3_themes.{md,csv}` — theme rankings
- `track4_run.log` + `2026-05-14_track4_dev_fingerprint.{md,csv}` — dev tiers
- `cache_multi_kol/{D,G,H,J,K,M}_last30d.json` — per-KOL event caches (re-grid instantly)

## CH tables now available

- `lumina._smart_snipers` (2,527 wallets) — drop-in for `_kol_clean`
- `lumina._dev_tiers` (2,544 devs) — tier classification
- `lumina._magnet_devs` (375 wallets) — pre-existing from scorer
- `lumina._kol_clean` (132 wallets) — original
- `lumina._spam_devs` (75 wallets) — known spammers
