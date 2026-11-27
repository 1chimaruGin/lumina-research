# Launch-health validation — 2026-05-01

## TL;DR

**Holders count and velocity are the real signals — far stronger than dev × theme.**

But there's an honest catch: **AUC 0.93 on holders ≠ tradable edge of 0.93**, because
seeing high holder count means we're already entering AFTER the rush pushed price up.
Need to think carefully about what's classification vs realized P&L.

## Method

Replayed every fourmeme token from the top-1,000 dev_score wallets through
`launch_health.py` up to block 10 (decide point). Then measured peak mcap from
blocks 11–144 (~60s window) for outcome.

- 235,598 unique tokens loaded
- 157,707 had valid entry/peak data (after filtering noise mcaps)

## AUC per component (≥5× pump vs RUG_FLAT, n_pos=2,545 / n_neg=122,556)

| Component | AUC | Interpretation |
|---|---|---|
| **holders_score** (count of unique non-dev buyers in 10 blocks) | **0.9350** | very strong — almost tautological since rush = pump |
| **velocity_score** (new buyers in blocks 4-10 vs 0-3) | **0.9160** | very strong, similar reason |
| bundle_score (5+ buyers in same block = sybil flag) | 0.4917 | no signal — bundle threshold not discriminating in this dataset |
| distribution_score (top-1 holder concentration) | **0.3974** | **inverted!** Concentrated holders correlate with PUMPS, not rugs. The 'whale risk' assumption is wrong on bonding curves. |
| dev_sell_score (1.0 if dev didn't sell) | 0.4566 | low signal at this stage; dev sells are rare in first 144 blocks |
| dev_score alone | 0.5683 | weak — confirms validation finding earlier |
| health_combined (weighted average) | 0.6285 | reasonable but watered down by bad components |
| dev × health combined | 0.5371 | multiplication WASHES OUT signal |

## What this tells us

### 1. The "good" components are tautological (but still useful for filter)

`holders_score` AUC = 0.93 because it's measuring: "did many people buy?" If many
people bought, price went up. This isn't really a predictor — it's an outcome.

But it IS a useful FILTER for entry decision: if at block 10 we've seen 10+ unique
buyers, we know a rush is happening. The question is whether to ride it OR exit.

### 2. Distribution score is BACKWARDS

We assumed top-1 holder >50% = whale risk. The data says the OPPOSITE: tokens with
concentrated single-buyer positions correlate MORE with pumps than rugs.

Hypothesis: a single big buyer signals genuine whale interest (a tracked KOL or
smart wallet sized up). Diffuse distribution may mean retail-only with no smart-money
catalyst. **Action: invert this score, or drop it.**

### 3. dev × health is WEAKER than either alone (0.54 vs 0.63)

Multiplication of two noisy 0.5-0.6 signals creates a U-shape distribution that
discriminates worse than either alone. **Use additive combination, not multiplicative**.

### 4. The lift curve still works in the top decile

| top X% by (dev × health) | n | mig % | ≥2× % | ≥5× % |
|---|---|---|---|---|
| 1% | 1,577 | **3.11%** | 31.26% | **5.71%** |
| 5% | 7,885 | 2.26% | 21.67% | 3.42% |
| 10% | 15,770 | 1.64% | 16.17% | 2.50% |
| 50% | 78,853 | 1.06% | 10.34% | 1.87% |

Top-1% has 3.5× lift on ≥5× pumps. Even with the muddy combination math, the top
tail still has signal.

## The hard question: AUC vs Realized P&L

`holders_score` AUC 0.93 sounds amazing. **But it's not directly tradable.**

To use it, we have to:
1. Wait until block 10 to observe holder count
2. By then, if 10+ buyers already bought, mcap is already pumped (often 2-3× from launch)
3. We enter at the post-rush price

So the LIVE entry price is correlated with the score itself. The "5× pump from entry"
in our backtest measures pump from a HIGH mcap that's already pre-pumped.

This explains the V3.1 paper trader's losses earlier — entered at $7-12k mcap
(post-rush), dumped 30% within seconds. The classifier was correct ("this token
will pump") but pumped TO our entry, not BEYOND it.

## Reformulated launch-health spec (corrections)

```
launch_health_score (v2):
  + 0.40 × holders_score       (n_holders_b10 sigmoid)
  + 0.30 × velocity_score      (rate of new buyers)
  + 0.15 × concentration_score (INVERTED top-1; concentrated = good)
  + 0.15 × dev_sell_score      (still hard veto if dev sells)

REMOVE bundle_score until we have a better detector.
```

## What to do for the entry strategy

The right framing isn't "predict pumps" — it's "find tokens where pump continues
AFTER our entry."

Two paths:

### Path 1: Enter EARLIER (before rush is fully visible)
- Decide at block 3 instead of block 10
- Sacrifice some classification accuracy for cheaper entry mcap
- Use dev_score + theme as the early filter (since at block 3 we don't yet have
  meaningful holder data)
- Run backtest at block 3 to compare

### Path 2: Enter at block 10 but only on tokens still EARLY in pump
- Skip if entry_mcap already > 2× launch baseline (we're chasing tops)
- Need to estimate launch baseline from dev's typical first-block mcap

### Path 3: Don't enter at all — accept this is a hard market
- Prior validations have all shown live realization < 50% of backtest
- Combined with the entry-mcap pre-pump effect, retail sniping with KOL signal may
  not have positive EV

## Files

- `launch-health/tools/launch_health.py` — core scoring (v1, needs distribution flip)
- `launch-health/tools/backtest.py` — historical backtest harness
- `launch-health/docs/DESIGN.md` — original design (now needs v2 update per findings)
- `research/2026-05-01_launch_health_backtest.csv` — 157,707 scored tokens
- `research/2026-05-01_launch_health_backtest_run.log` — full run output
- `research/2026-05-01_launch_health_findings.md` — this report

## Next decision

(a) **Implement v2 launch-health** (additive weights, invert distribution, drop bundle) and re-backtest to see if it helps.

(b) **Test entry at block 3** instead of block 10 — does dev_score + theme alone (no holder data) get tradable edge before rush pumps mcap?

(c) **Pause and reconsider** — the data may be telling us this game is structurally hard at retail. The realized-P&L-vs-classification gap is the elephant.
