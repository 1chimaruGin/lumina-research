# DCLONE_V1 spam-dev bias — quantified (2026-05-01)

## TL;DR

User accusation was correct, and worse than they thought. The +$200/day DCLONE_V1
backtest was **95% spam-driven**. Honest number after anti-spam filter: **+$9/day**
backtest (~$4-7/day live), at 0.03 BNB position.

**This is not a viable retail strategy.**

## Bias mechanism discovered

`_curated_kols` (the "207 priority KOL wallets" used to compute `curated_kols_b10`)
is heavily polluted with **dev wallets masquerading as KOLs**.

```
Of 207 curated KOLs:
  132 (64%) are pure traders (never devved a token)
   30 (14%) devved 1-4 tokens (occasional)
   30 (14%) devved 5-20 tokens (frequent)
   45 (22%) devved >20 tokens (POWER DEVS / token factories)

Top 5 "fake KOLs" by tokens-devved:
  0x1ef832120aa68c650e84df4769c5d9616d914014  →  1,975 tokens
  0xeeefff8ce2710fa490e0fcb794235e873c252d2e  →  1,451 tokens
  0x8dbef7eee8c691dc802f8e563112eb3adcbb5b23  →  1,196 tokens
  0xae0ae9487065b20d190a21e870c98aa7912b90bb  →  1,149 tokens
  0x049ac9610a0ceddae2b267f06f6a666176184bf6  →    869 tokens
```

These wallets are token-spam factories that somehow earned the "curated KOL" tag.
When they create token A, they self-buy at block 0 with 0.001 BNB ($0.60). When
they create token B, their wallet (still tagged as a "KOL") shows up in token B's
first-buyers list — inflating `curated_kols_b10`.

### Smoking gun example

`0xbc46912a3f76acbb3d0c61ba98085b167d075059` (also a "curated KOL"):
- Devved 27 tokens
- Self-bought all 27 at block 0 for exactly **0.000990099 BNB** each
- Token names: "FUNDED BY SBF'S WALL", "READ TWEET SBF'S DEV", "USD IS BAD",
  "ITS CHINESE CHAIN", "vamp niggers", etc. — clear spam factory pattern
- Each token's `curated_kols_b10` was inflated by this self-buy

Multiplied across 75 such wallets, this drives ~85% of "KOL early buys" across
the dataset.

## Quantified P&L impact (DCLONE_V1, SL=70% TP=10× hold=100blk size=0.03BNB)

| Universe | #tokens | trades | $/trade | $/day | total PnL | win % |
|---|---|---|---|---|---|---|
| **A. ORIGINAL** (filter as-was) | 18,112 | 15,400 | +$6.14 | **+$194** | +$94,607 | 48.5% |
| **B. NO_SPAMDEV** (drop 75 fake-KOL devs) | 1,337 | 1,183 | +$6.61 | +$16 | +$7,821 | 53.8% |
| **C. CLEAN_KOL** (`curated_kols_b10_clean`: real KOLs paying ≥0.005 BNB, no self-buys) | 383 | 334 | +$13.86 | +$9.50 | +$4,629 | 73.4% |
| **D. BOTH** (clean KOL + no spam dev) | 380 | 314 | +$14.31 | **+$9.23** | +$4,495 | 74.5% |

**A → D collapse: $/day -95%, universe -98%.**

Notable: per-trade edge actually GOES UP after filtering ($6 → $14) and win rate
nearly doubles (48% → 74%). What remains is real signal — but the sample is so
much smaller that total $/day is tiny.

## Definitions used

- `_spam_devs` = curated_kols ∩ {wallets that devved 5+ tokens}.
  This 75-wallet set captures the dev/KOL hybrids who are predominantly devs.
- `curated_kols_b10_clean` per token = `countDistinct(buyer)` where:
    - `buyer ∈ (_curated_kols MINUS _spam_devs)` (132 clean KOLs)
    - `buyer != t.dev_wallet` (drops self-dev buys)
    - `quote_in / 1e18 >= 0.005` (drops dust < ~$3 buys)
    - `block - create_block <= 10`

## Files

- `dclone-snipe/tools/backtest_dclone_clean.py` — comparison harness
- `dclone-snipe/data/2026-05-01_dclone_antispam.log` — full run output
- `lumina._spam_devs` (75 rows) — blacklist of dev wallets to skip
- `lumina._kol_clean` (132 rows) — purified KOL set
- `lumina._kol_b10_clean` (4,739 rows) — per-token clean KOL early-buy count

## Implications for live trader

The deployed `live_dclone_trader.py` uses the polluted `curated_kols_b10`
metric in real time, so it would have been firing on the same 18,112 fake-signal
universe — explaining the live $0/day result vs $200/day backtest.

**Action items:**
1. Update `live_dclone_trader.py` to use `_kol_clean` set (drop the 75 fake KOLs)
2. Add `dev_wallet ∈ _spam_devs` as a hard SKIP gate
3. Require `quote_in >= 0.005 BNB` for KOL-rush buys to count
4. Re-evaluate whether $9/day backtest justifies running the strategy at all

The cleaner answer: **stop chasing BSC retail KOL-copy.** The 5-strategy live
losing streak ($-322 / 286 trades) wasn't bad luck — it was the predictable
result of training on signal that was 95% noise.

## Connection to ETH pivot

The 2026-05-01 ETH backtest projected $29-43/day live. After this DCLONE
audit, that ETH number is now the only positive-EV path standing across all
six strategies tested. The economics still favor either:
- ETH + Frankfurt mempool (€80-100/mo, $29-43/day projected)
- Closing the BSC retail track entirely
