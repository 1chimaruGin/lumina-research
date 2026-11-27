# Score validation — full population + temporal split (2026-05-01)

## Summary

**The (dev_score × theme_multiplier) score is REAL but WEAK.** Top-1% by score gets
2-4× lift on migration and pumps. AUC overall is 0.50 — basically random across the
full population. The signal lives entirely in the high-score tail.

**Major finding: temporal drift is real.** Train→val→test performance is non-monotonic.
The score works on recent data (test period: AUC 0.62, 4.8× lift on 5× pumps) but
broke during a middle period (val: AUC 0.47, worse than random).

**Implication: this score alone is NOT enough to trade on.** Need launch-health
component (Step 3) as a second-stage filter.

## Tier 1 — full population (1,084,913 tokens scored)

### Outcome distribution

| Bucket | n | % of pop | avg_score | p50 | p90 |
|---|---|---|---|---|---|
| MIGRATED | 9,501 | 0.88% | 0.0083 | 0.0000 | 0.0219 |
| HUGE_WIN (≥10×) | 1,232 | 0.11% | 0.0064 | 0.0000 | 0.0190 |
| BIG_WIN (5-10×) | 7,824 | 0.72% | 0.0091 | 0.0000 | 0.0230 |
| WIN (2-5×) | 54,007 | 4.98% | 0.0106 | 0.0000 | 0.0316 |
| MILD (1.3-2×) | 110,437 | 10.18% | 0.0094 | 0.0004 | 0.0269 |
| **RUG_FLAT** (<1.3×) | **901,912** | **83.13%** | 0.0056 | 0.0000 | 0.0157 |

**83% of tokens are rugs/flats.** Very low base rate for any pump. The score
distribution barely separates winners from rugs — most tokens get score = 0.

### AUC (the honest verdict)

```
AUC (WIN+ vs RUG_FLAT) = 0.5032   ← basically random
AUC (migrated vs not)  = 0.4705   ← worse than random!
AUC (≥5× pump vs RUG)  = 0.4869
```

**These are bad numbers.** AUC = 0.5 means our score has no rank-discrimination
overall. The migrated AUC <0.5 says migrated tokens get LOWER scores than non-migrated
on average — which is a sign the score is mis-calibrated, or migration is dominated
by tokens our score doesn't see.

### But the lift curve tells a different story

| top X% by score | n | migration % | ≥2× % | ≥5× % | ≥10× % |
|---|---|---|---|---|---|
| **1%** | 10,849 | **1.81%** | 16.24% | **2.46%** | 0.34% |
| 5% | 54,245 | 1.26% | 11.92% | 1.87% | 0.36% |
| 10% | 108,491 | 1.02% | 10.15% | 1.76% | 0.46% |
| 50% | 542,456 | 0.72% | 5.88% | 1.00% | 0.20% |
| 100% | 1,084,913 | 0.88% | 6.36% | 1.17% | 0.27% |

Top-1% has **1.81% migration rate vs 0.88% baseline** = **2.06× lift**.
Top-1% has **2.46% ≥5× pump rate vs 1.17% baseline** = **2.10× lift**.

So the score IS useful at the extreme top, even though AUC across full distribution
is bad. This is consistent with the dev-score being mostly 0 (most devs aren't in
our 21k list) and only the high-quality tail mattering.

### Top-1% vs Random-1%

| Metric | Top-1% | Random-1% | Lift |
|---|---|---|---|
| Migration | 1.81% | 0.77% | **2.4×** |
| ≥5× pump | 2.46% | 1.11% | **2.2×** |

If we trade only the top-1% scored tokens, we'd see ~2× more wins and migrations.
At 1.08M tokens / 487 days = **2,228 tokens/day**, top-1% is **~22 trades/day**.

## Tier 2 — temporal split (drift check)

We split 1.08M tokens by `first_block` into thirds:

```
Train  (Dec'24 → mid'25):  first_block <  63,931,568
Val    (mid'25 → late'25):  first_block ∈ [63,931,568, 74,748,121)
Test   (late'25 → Apr'26): first_block >= 74,748,121
```

| Split | n | AUC ≥5× vs RUG | Top-1% mig lift | Top-1% 5× lift |
|---|---|---|---|---|
| Train | 361,637 | 0.5382 | **3.1×** | **6.0×** |
| Val | 361,638 | **0.4745** ⚠️ | 1.9× | 2.2× |
| Test | 361,638 | **0.6206** | **3.8×** | **4.8×** |

### What this tells us

- **Train (oldest):** model fits its own training period well (which is expected — the dev composite was computed on this data).
- **Val (middle):** **AUC 0.47 = WORSE than random.** The score actively hurt during this period. Drift is real and severe.
- **Test (newest, Jan-Apr 2026):** **AUC 0.62, lift 4.8×.** This is the regime we'd actually be trading in. Looking good here.

The val-period collapse is a red flag. Possible causes:
1. KOL set churn (the 207 wallets had different active members during val period)
2. Theme regime shift (themes that were hot in 2024 weren't in mid-2025)
3. Dev cohort turnover (devs who attracted KOLs during train had retired by val)

The test-period recovery suggests the current state of the world matches training
better than val-period did — possibly because we're back in a "CZ-driven" narrative
phase. **This is fragile**.

## What's actually actionable

### What works
1. **Top-1% filter** — ~2× lift on migration AND 5× pumps. ~22 trades/day.
2. **Test-period performance** — 4.8× lift on 5× pumps on the most recent data.
3. **Combined with launch-health** (Step 3) — should push lift higher on the top-1%.

### What doesn't work
1. **Trading top-50% or wider** — score is noise, AUC < 0.51.
2. **Relying solely on dev × theme score** — without launch-health filter, we'd
   eat lots of false positives even in the top-1%.
3. **Assuming stable performance over time** — val-period failure says we need
   real-time monitoring + retraining.

## Numerical context

If we'd traded the top-1% by score during the test period (Jan-Apr 2026):
- ~120 days × top-1% rate ≈ ~22 tokens/day
- 4.8% would hit ≥5× peak (we wouldn't realize all of this in live)
- Realistic real-PnL realization: probably 10-30% of backtest given live realization is ~50% of theoretical edge

We're looking at maybe **1-3 high-conviction trades per day** if launch-health adds
its filter on top. That's the realistic shape.

## Decision

**Continue building launch-health (Step 3).** The validation tells us:
- The score has real but weak signal
- We need a second filter (launch-health) to make this tradeable
- Even with launch-health, expect 1-3 high-quality trades per day, not 20+

This is the honest expectation. No more "$200/day backtest" promises.

## Files

- `validate_score_full.py` — validation script
- `2026-05-01_validation_run.log` — full output
- `2026-05-01_validation_lift.csv` — lift curve table
- `2026-05-01_validation_auc.json` — AUC + key numbers (machine-readable)
- `2026-05-01_validation_findings.md` — this report
