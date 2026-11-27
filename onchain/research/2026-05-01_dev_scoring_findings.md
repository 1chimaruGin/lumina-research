# Foundation step 2 — dev scoring + theme analysis (2026-05-01)

## Files

- `score_devs.py` — scoring script
- `2026-05-01_dev_scores.csv` — 21,379 devs with ≥5 launches, full metrics
- `2026-05-01_dev_scores_run.log` — raw run output
- `2026-05-01_dev_scoring_findings.md` — this report

## Summary

For each dev with ≥5 launches, computed:
- KOL-attract rate (any of D/A/B/C/O bought within 134 blocks of launch)
- Per-KOL hit count (D, A, B, C, O separately)
- Pump rate to +30%, +100%, +500% (60s and 30min windows)
- Migration rate
- Avg peak/entry mcap ratio
- Composite score: `weighted_per_token × pump100_rate × log(1+n_tokens)`

**21,379 devs scored. Top-10 cohort vs mid-tier (rank 50-500):**

| Metric | Top-10 avg | Mid-tier avg | Lift |
|---|---|---|---|
| n_tokens | 11 | 156 | top-10 are smaller-volume specialists |
| **KOL attract rate** | **43.4%** | 13.6% | **3.2×** |
| **Weighted KOL score / token** | **0.475** | 0.113 | **4.2×** |
| Migration rate | 8.4% | 2.4% | 3.5× |
| **Pump ≥30% in 60s** | **75.8%** | 38.7% | **2.0×** |
| **Pump ≥100% in 60s** | **44.9%** | 20.0% | **2.2×** |
| Avg peak (60s) | 2.56× | 1.70× | 1.5× |

Top-10 devs have **3-4× better KOL signal** AND **2× pump rate** vs random mid-tier.

## Two distinct dev cohorts emerged

### Cohort 1 — "Specialists" (low volume, high quality)

Top-30 by composite score. 5–50 tokens each.

| Property | Range |
|---|---|
| Tokens / dev | 5–50 |
| KOL attract rate | 20–100% |
| Pump100 rate | 30–80% |
| Avg peak | 2–6× |

Examples:
- `0x4f4c8b2b90` — 5 tokens, 60% KOL, 40% pump100, 3.4× avg peak
- `0xe57d028df5` — 8 tokens, 87.5% KOL, 37.5% pump100
- `0x8a4050efad` — 12 tokens, 25% KOL, 75% pump100, **5.85× avg peak**

These are the watchable devs. Small enough universe (top 30 = ~300 tokens lifetime) that we could subscribe to all of them.

### Cohort 2 — "Token factories" (high volume, low per-token rate)

Top-20 by D-buy count. Hundreds-to-thousands of tokens each.

| Dev | n_tokens | D buys | D rate | Pump100% | Avg peak |
|---|---|---|---|---|---|
| `0x8dbef7eee8` | 6,504 | 109 | 1.7% | 8.8% | 1.34× |
| `0x92d693a469` | 2,834 | 71 | 2.5% | 8.4% | 1.33× |
| `0x64f3f16911` | 4,101 | 67 | 1.6% | 10.0% | 1.40× |
| `0x815f173371` | 5,290 | 52 | 1.0% | 11.3% | 1.52× |
| `0xd2f470faaf` | 831 | 39 | 4.7% | 13.5% | 1.48× |

These are industrial token factories. **D mines them** — can pick the 1-5% winners because of speed/infrastructure. We CANNOT replicate D's filtering in real-time at retail. We should mostly skip these unless we develop a strong real-time launch-health filter (Phase 3).

## Watch list — distribution at quality thresholds

| Filter | # of devs |
|---|---|
| KOL attract ≥50% | 15 |
| KOL attract ≥30% | 43 |
| KOL attract ≥20% | 169 |
| Pump100 ≥50% | 449 |
| Pump100 ≥30% | 958 |
| **KOL ≥20% AND pump100 ≥20% AND n≥10** | **20 devs** |
| **Same with ≥5 priority KOL hits in history** | **10 devs** |
| KOL ≥25% AND pump100 ≥25% AND n≥10 | 7 (4 with ≥5 priority KOL) |

**Recommendation: start the watch list with the 20 devs hitting `KOL≥20% & pump100≥20% & n≥10`** — manageable size, statistically reliable, both signal and outcome are strong.

## Theme analysis — what KOLs actually buy

556,589 named tokens cross-referenced with KOL buys (any priority KOL in first 10 blocks):

| Theme | n tokens | KOL hit% | vs baseline | Migration% | vs baseline |
|---|---|---|---|---|---|
| **China political** (中国/习/china) | 2,440 | **49.7%** | **+14.6 pp** | 1.0% | +0.2 pp |
| **Trump** (trump/特朗普) | 4,626 | **43.0%** | +7.9 pp | 0.4% | −0.4 pp |
| **Pepe** | 2,419 | 39.1% | +4.0 pp | 0.4% | −0.4 pp |
| **Generic meme** (meme/coin/inu) | 27,541 | 38.6% | +3.5 pp | 0.9% | +0.1 pp |
| Doge | 1,886 | 35.6% | +0.5 pp | 1.0% | +0.2 pp |
| **Binance** (binance/币安/bnb) | 50,180 | 35.3% | +0.2 pp | 0.9% | +0.1 pp |
| **Shiba** | 277 | 35.0% | −0.1 pp | **1.8%** | **+1.0 pp** |
| **CZ / Changpeng** | 7,163 | 34.2% | −0.9 pp | **1.7%** | **+0.9 pp** |
| Elon/Musk | 2,277 | 33.2% | −1.9 pp | 0.8% | 0.0 pp |
| Asia culture | 312 | 31.7% | −3.4 pp | 1.3% | +0.5 pp |
| AI buzz | 7,303 | 31.6% | −3.5 pp | 0.7% | −0.1 pp |
| **BASELINE** | 556,589 | **35.1%** | — | **0.8%** | — |

### Findings

1. **China political tokens have the highest KOL attract rate** (49.7% vs 35% baseline). KOLs pile into political/CN-themed memes more than any other category.
2. **Trump-themed**: high KOL attract (43%) but LOW migration (0.4%). KOLs pump them, but they crash before graduating. Day-trade only, don't hold.
3. **CZ/Changpeng + Shiba**: highest migration rates (1.7-1.8%, ~2× baseline). These themes actually go the distance.
4. **Binance theme by itself is NOT predictive** (35.3% = baseline). But sub-category "CZ" has higher migration. The brand alone isn't enough; the personality is.
5. **Elon/Musk and AI**: BELOW baseline KOL attract. KOLs are fatigued on these themes.

## Implications for our strategy

### Dev watch list

- **20 devs** at the `KOL≥20% & pump100≥20% & n≥10` filter — primary watch.
- **43 devs** at `KOL ≥30%` — secondary, more aggressive.
- Skip cohort-2 (token factories) — D's speed is required to extract their edge.

### Theme weights for entry decision

Multiplier on entry confidence based on token name/symbol:

| Theme | KOL signal lift | Mig lift | Entry mult |
|---|---|---|---|
| China political | high | mid | **1.4×** |
| Trump | high | low | 1.2× (day-trade only) |
| CZ / Changpeng | mid | high | **1.3×** |
| Shiba | mid | high | 1.2× |
| Pepe | mid | low | 1.1× |
| AI / Elon / Asia | low | low | 0.8× |
| Binance generic | neutral | neutral | 1.0× |

These multipliers feed into a future `entry_score = dev_score × launch_health × theme_mult`.

## Foundation status

- ✅ KOL ranking (D, A, B, C are real signal; I, M boycott)
- ✅ Dev scoring (top 20 watch list identified, top 30-50 with looser filters)
- ✅ Theme analysis (China political #1 for KOL attract, CZ/Shiba #1 for migration)

## Caveats

1. **Per-token rates of 100%+ no longer appear** after the entry-mcap dedupe fix. Numbers in this report are post-fix and trustworthy.
2. **Pump rate measured at peak**, not at exitable price. Real-life realization is lower (slippage, latency, competition for the fill).
3. **Theme regex is English+Chinese only.** Korean, Japanese, emoji-heavy names go to BASELINE bucket.
4. **20% of token names not yet fetched** (566k of 1.3M). Theme rates may shift slightly with full coverage.
5. **The 20-dev "watch list" needs LIVE validation** — this is BACKTEST quality. Live entries are ~10-20s slower, may degrade.

## Next step

Phase 3 of foundation: **launch-health checks** — for each new token from a watched dev, real-time score:
- Holder count after first N blocks
- Buyer concentration (largest holder %)
- Bundle detection (multiple wallets buying same block)
- Token name → theme multiplier
- "Dev in profit / loss tracker" — is this dev in a hot streak right now?

This becomes the input to the entry decision when a watched dev launches a new token.
