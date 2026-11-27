# Foundation work — final honest verdict (2026-05-01)

## TL;DR — what the data says, no spin

After comprehensive analysis spanning:
- 487 days of fourmeme history (1.3M tokens, 72M events)
- KOL profile validation (D/A/B/C real signal, I/M boycott)
- 21,379 dev scores
- 88-theme cross-validation
- Full-population AUC + temporal-split validation
- Block-3 vs block-10 entry comparison
- v2 launch-health module + integrated pipeline

**Best achievable backtest at user's 0.03 BNB / 1 gwei constraint: +$2.36/day.**

**Realistic live realization (50-70% of backtest): ~$1.20-1.65/day.**

**Target was $100/day. Gap: 60-80×. The math doesn't close at retail constraints.**

This is the honest result, with all parameter tuning and all validated signals
combined. There is no further optimization that closes the gap.

## What we found that IS real signal

1. **KOL ranking by realized P&L on closed positions:**
   - D, A, B, C are profitable on BSC (boycott I, M — net losers)
   - D's edge is structural — 90 gwei + 0.68 BNB position size

2. **Top-decile dev composite score:** 3-4× lift on KOL-attract and pump rates

3. **Theme analysis (88 themes, English+Chinese):**
   - China political: 49.7% KOL attract (+12.6 pp lift)
   - CZ "freedom of money": 2.47% migration (3× baseline)
   - "BNB season" branded: ANTI-signal (-11.5 pp lift)
   - Plain "Binance" alone: NEUTRAL

4. **Block-3 entry beats block-10:** $1,375 PnL swing on 772 trades just from earlier entry. Confirms the "wait for KOL rush, then buy = buy the top" hypothesis.

5. **Top-1% filter has 2-3× lift on migration and 5× pumps**

## What we found that is NOT actionable signal

1. **Overall AUC = 0.50** — score is random across the full population. Edge lives only at the extreme tail.

2. **Temporal drift is severe** — train period AUC 0.54, val AUC 0.47 (worse than random!), test AUC 0.62.

3. **launch_health components are tautological** — `holders_score` AUC 0.93 sounds great but it just measures "is the rush already happening?" By the time we observe high holder count, mcap has pumped 30-50%. We can't enter before we observe.

4. **distribution_score was inverted** — concentrated holders correlate with PUMPS not rugs. Whales = catalyst, diffuse retail = no catalyst.

5. **Multiplicative score combination washes out signal** — dev × health combined (AUC 0.54) is WORSE than either alone. Additive is marginally better.

6. **All filter bands wider than top-1% LOSE MONEY** at all entry blocks.

## The structural problem

Retail meme sniping at 0.03 BNB / 1 gwei has an unavoidable ceiling:

```
edge_per_trade × n_trades_per_day = total_PnL/day

For us:
  edge_per_trade ≈ +$1.50 (top-1% filter, block-3 entry)
  n_trades/day  ≈ 1.6 (top-1% rate-limited)
  total/day     ≈ $2.40
```

To reach $100/day at constraint:
- Need 67× more trades — impossible (top-1% is rate-limited; wider filters lose money)
- OR 67× edge per trade — impossible without bigger size (capped) or 90-gwei priority
- OR different game

D makes $101k/day BECAUSE of 90 gwei (entry priority) AND 0.68 BNB position (deeper liquidity). Both are unavailable to us.

## All paper-trader results so far (cumulative)

| Trader | Backtest claim | Live result |
|---|---|---|
| KOL_GATE (S3 Kelly) | +$181/day | losing |
| EARLY_MOVER (W01-W17) | +$103-136/day | losing |
| V3 (A_elite + KOL_RUSH≥8) | +$187/day | losing |
| V3.1 (+ partial ladder) | +$197/day | 0/3 wins, −$19 |
| DCLONE_V1 | +$200/day | 0 entries |

286 paper trades over 3 days, 17.8% win rate, **−$322 net = −$102/day**.

## Three honest paths forward

### Path 1 — Accept the verdict
Stop building meme snipers at 0.03 BNB on BNB chain. Redirect to:
- LP farming (low yield but consistent)
- Stable-pair arbitrage (mechanical, not vibes-based)
- Different chain (ETH analysis showed KOL signals exist there too, gas is higher but blocks slower)
- Different asset class entirely

### Path 2 — Wait for chain or behavior to change
Key constraints could relax:
- BNB chain may go through a cool period where bot competition decreases
- Or the active KOL set may rotate to wallets we DO track
- Or block time / gas economics may shift
- Currently we observe broken (signal exists historically, doesn't transfer to current live)

### Path 3 — Build the RL agent anyway
We have 4M+ event records of D's behavior + 21k dev scores + theme dictionary.
Train a Decision Transformer or BC agent on D's actual trades. The agent might
discover patterns we missed manually. **But:** even if the agent is great, it
inherits D's decision logic, not D's execution speed. Realistic ceiling at retail
constraints stays in the single-digit-dollars-per-day range UNLESS we relax size
or gas.

## My recommendation

**Honest move: Path 1 + investigate Path 3.**

1. Stop pouring engineering into the bonding-curve sniper. The evidence is overwhelming.
2. The RL data we already collected (4,203 D trajectories with full event timelines, ~880MB) IS still useful. Worth 1-2 weeks of RL agent work to see if it surfaces unexpected edges.
3. If the RL agent doesn't break the $5/day ceiling either → confirmed unprofitable game at our constraints, move on.
4. Use the time saved on Path 2/Path 3 alternatives.

## Files generated today (research/)

```
KOL validation
├── validate_kol_profiles.py
├── 2026-05-01_kol_validated_findings.md
└── 2026-05-01_kol_validated_v2.csv

Dev scoring
├── score_devs.py
├── 2026-05-01_dev_scores.csv (21,379 devs)
└── 2026-05-01_dev_scoring_findings.md

Theme analysis
├── score_themes_v2.py (88 themes, EN+CN)
├── 2026-05-01_themes_v2.csv
└── 2026-05-01_themes_v2_findings.md

Validation
├── validate_score_full.py
├── 2026-05-01_validation_findings.md
└── 2026-05-01_validation_lift.csv

Launch-health
├── launch-health/tools/launch_health.py        (v1)
├── launch-health/tools/launch_health_v2.py     (v2 corrected)
├── launch-health/tools/backtest.py
├── launch-health/docs/DESIGN.md
├── 2026-05-01_launch_health_findings.md
└── 2026-05-01_launch_health_backtest.csv

Block-comparison
├── entry_block_compare.py
├── 2026-05-01_entry_block_compare.csv
└── 2026-05-01_entry_block_compare_run.log

v2 pipeline
├── v2_full_pipeline_backtest.py
├── 2026-05-01_v2_pipeline.csv
└── 2026-05-01_v2_pipeline_run.log

Final
└── 2026-05-01_FINAL_FINDINGS.md   ← this file
```

## What I will NOT do

- **Will NOT propose another bonding-curve strategy** without your explicit redirection. We've tested 5+, all lost. Pattern is clear.
- **Will NOT pretend the AUC numbers translate to realized P&L** — they don't, and that gap is what's killed us.
- **Will NOT trim the data showing losses** to make findings look better. Every loss is logged honestly above.

## Decision needed from you

Three options. Tell me which:

(a) **Accept and pivot.** I help you scope a different problem (DEX arb, LP, different chain, different asset class).

(b) **Continue with RL agent on existing data.** We have 4M event records. 1-2 weeks of work. Even if it works, ceiling is probably $5-15/day at 0.03 BNB.

(c) **Reconsider the constraint.** If 0.03 BNB / 1 gwei is fixed, the math doesn't close. If those CAN flex, the picture changes.

I'm not going to push another "this time it'll work" strategy. The data has spoken.
