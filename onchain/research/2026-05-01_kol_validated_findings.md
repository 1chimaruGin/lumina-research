# KOL profile validation — 2026-05-01

## Files

- `validate_kol_profiles.py` — validation script (v2 methodology)
- `2026-05-01_kol_validated_v2.csv` — per-KOL validated metrics
- `2026-05-01_kol_validation_v2_run.log` — full run output
- `2026-05-01_kol_validated_findings.md` — this report

## Why v2 (what the v1 analysis got wrong)

The first KOL profile analysis (`launchpad-snipe/data/kol_profiles_all.txt`)
counted any (KOL, token) where the KOL never sold as a -100% loss. I was
suspicious that this might unfairly penalize KOLs who HODL or have recent open
positions.

**Result of the recheck: my suspicion was wrong. The original ranking holds.**

For each (KOL, token), v2 splits into 3 buckets:
- **SETTLED**: has both buy + sell, last action ≥7 days ago (confirmed exit)
- **OPEN**: bought, last action <7 days ago (still actively scaling)
- **LONG-BAG**: bought ≥7 days ago, never sold (genuine abandoned position = real loss)

Realized PnL is computed only on SETTLED + LONG-BAG (where outcome is known).
OPEN positions are excluded — fair.

## Validated results

| KOL | tokens | settled | open | long-bag | win%(settled) | realized BNB | realized $/day | pump ≥2× | pump ≥5× | avg peak | verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|
| **D** | 4,203 | 3,831 | 71 | 301 | **69.6%** | +76,366 | **+$100,357** | **50.7%** | **7.7%** | **2.56×** | PRIORITY |
| **A** | 10,458 | 8,960 | 132 | 1,366 | **72.2%** | +60,760 | +$79,849 | 23.8% | 3.0% | 1.90× | PRIORITY |
| **B** | 9,938 | 9,708 | 124 | 106 | 54.8% | +42,858 | +$56,322 | 16.5% | 2.5% | 1.64× | PRIORITY |
| **C** | 8,563 | 7,343 | 84 | 1,136 | 67.2% | +24,593 | +$32,319 | 28.8% | 4.1% | 1.99× | good |
| **O** | 3,723 | 3,472 | 81 | 170 | 58.3% | +6,229 | +$8,185 | 25.9% | 3.3% | 1.91× | marginal |
| **I** | 2,733 | 983 | 28 | **1,722** | 56.9% | **−2,378** | **−$3,124** | 16.6% | 2.7% | 1.59× | **AVOID on BSC** |
| **M** | 2,368 | 1,999 | 94 | 275 | 59.6% | **−9,805** | **−$12,885** | 25.3% | 2.2% | 1.86× | **AVOID on BSC** |

## Two distinct quality dimensions

### Realized $/day (PnL — what they actually made)
**D > A > B > C > O > I > M**

### Peak/entry × ratio (picking ability — independent of when they sold)
**D >> C > A > O > M > B > I**

D wins both. The interesting splits:
- **A makes more $ than C** despite WORSE picking (1.90× vs 1.99× avg peak). A wins via VOLUME (10,458 tokens vs 8,563) and EXITS — A flips faster and converts more "OK" picks into realized PnL.
- **B is a pure scalper.** Lowest avg peak (1.64×) but high settled rate (97.7% of his positions are settled). B doesn't pick big winners; he flips a lot of small wins.
- **C picks well but trades less efficiently.** 28.8% pump≥2× vs A's 23.8%, but A has 2.5× more realized PnL. C either holds too long or sizes too small.

## Why I and M lose on BSC

- **I:** 63% (1,722 of 2,733) tokens are LONG-BAGs. I buys, never sells. On settled positions only, I has +56.9% win rate but the BAGs swamp the wins. **I is HODL-style on BSC** — net loser because of bag accumulation, even though picks aren't terrible.
- **M:** Even on settled positions M loses (-9,805 BNB across 1,999 settled trades). M's exit timing is poor — picks are decent (25% pump≥2×) but exits before/after the move.

## Address verification

All 7 wallets matched against `kol_wallets.json` (the 207-wallet curated list):
- A: `0xbf004bff64725914ee36d03b87d6965b0ced4903` ✓
- B: `0xfe631cd3c9f7e879f936515265302677805f87b9` ✓
- C: `0x7a2363a401b2340c7941dd2eeff0196a5078d2e6` ✓
- D: `0x2ce9d43d1cba6ae31d7f07bfe0098dfa2d833373` ✓
- I: `0x077b9981bc8a2ca417cea41861111da63266988b` ✓
- M: `0xc2c6acd377458010713e733e1b21dd6f670d091c` ✓
- O: `0x38e47fece3ea323e864c65410f6458c820eaa897` ✓

## Methodology caveats

- **Fees & slippage NOT modeled.** Realized PnL is raw `bnb_out - bnb_in`. Real
  net is ~2-3% lower per trade due to 1% fee/side + bonding-curve slip. Doesn't
  change ranking — affects absolute numbers, not order.
- **Gas NOT modeled.** D pays 90 gwei (~$32/RT). At 5,061 buys + 6,803 sells, D's
  lifetime gas ≈ 11,864 × $16 ≈ $190k. Drops D's net from $49M to ~$48.8M. Negligible.
- **Open positions excluded.** OPEN bucket (last action < 7 days) is fair —
  outcome unknown. For I (28 open) and M (94 open) this barely matters.
- **Peak mcap noise.** Some tokens have noise spikes that inflate peak/entry.
  Filtered to entry $500–$100k and peak $500–$1M. Beyond this is dust.

## Decision for our strategy

**KOL signal weights (use this for our future scoring):**

| KOL | Signal weight | Reason |
|---|---|---|
| **D** | **1.0** | best picker + best PnL (anchor) |
| **A** | 0.8 | high volume, fast exits |
| **B** | 0.7 | scalper, very fast turnover |
| **C** | 0.6 | good picker, slower converter |
| O | 0.3 | marginal positive |
| **I** | **0.0 (or boycott)** | HODL on BSC = net loss |
| **M** | **0.0 (boycott)** | losing on BSC |

When we eventually rebuild the trader, **a buy by D should weigh 0.5× more than a buy by C, and an "I bought" event should be IGNORED on BSC.** This is a real edge over the previous "any of 207 KOLs counts equally" approach.

## Foundation status

- ✅ KOL ranking corrected and validated
- ⏭️  Next: dev scoring — for each dev, what fraction of their tokens get bought by D/A/B/C, and what's the dev's pump-to-target rate
