# KOL D — follow-up analyses (2026-05-03)

## 1. What predicts D's BIG positions?

Compare top 25% biggest-position tokens vs bottom 25%:

| Metric | BIG (top 25%) | SML (bottom 25%) | ratio |
|---|---|---|---|
| n tokens | 978 | 979 | — |
| Avg position BNB | 285.03 | 0.5627 | **507×** |
| Median position BNB | 410.07 | 0.5881 | 697× |
| Win % | 63.5% | 77.7% | — |
| Avg P&L per trade | $+73,608 | $+119.26 | **617×** |
| Total P&L | $+71,989,075 | $+116,760 | — |
| Avg holders by b5 | 6.7 | 6.9 | 0.98× |
| Avg holders by b10 | 12.9 | 14.3 | 0.90× |
| Avg pump by b3 | 1.375 | 1.243 | 1.11× |
| Avg curated_kols by b10 | 5.32 | 6.08 | — |
| Median entry offset (blk) | 3 | 26 | — |
| % with prior_migs ≥ 1 | 4.5% | 2.8% | — |
| % with has_kol_b3 | 47.9% | 42.4% | — |
| Top tiers | B_proven=741, C_active=103, D_known=73 | B_proven=714, D_known=92, C_active=86 | — |

**Conclusions (correcting initial read):**

The single sharpest predictor is **entry_offset**: median 3 blocks for BIG vs 26 for SML
(8.7× faster). When D goes big, he's at +3 blocks (1.4s after creation). When he
probes small, he's at +26 blocks (12s).

Other features are surprisingly **non-discriminating**:
- holders_b10: BIG=12.9 vs SML=14.3 — *same* (SML actually slightly higher)
- holders_b5: BIG=6.7 vs SML=6.9 — *same*
- pump_b3: BIG=1.375 vs SML=1.243 — slight edge to BIG (+10%) but tiny
- prior_migs ≥ 1: BIG=4.5% vs SML=2.8% — small edge
- has_kol_b3: BIG=47.9% vs SML=42.4% — small edge
- Win rate is *worse* for BIG (63.5%) than SML (77.7%) — D KNOWS he's taking
  more uncertain bets when he sizes up, but the winners pay massively

**The on-chain features in our `features_mig` table do NOT predict D's sizing.**
He's reading something else — pre-launch dev relationships, theme cues from token
name/symbol, off-chain signals from Telegram/X, or simply faster judgment of
"this looks like a winner" within the first ~1.4s of seeing a token launch.

**The fastest signal we CAN use**: D commits big when entering at +1-5 blocks
(~0.5-2.3s after creation). Slow entries (+15+ blocks) are scout-size probes.

## 2. Scout-vs-commit: D's scaling-in pattern

Distribution of n_buys per D-token (across 4,216 tokens):

| n_buys | Tokens | % | Cum % |
|---|---|---|---|
| 1 | 3,579 | 84.9% | 84.9% |
| 2 | 485 | 11.5% | 96.4% |
| 3 | 114 | 2.7% | 99.1% |
| 4 | 23 | 0.5% | 99.6% |
| 5 | 8 | 0.2% | 99.8% |
| 6 | 5 | 0.1% | 100.0% |
| 9 | 1 | 0.0% | 100.0% |
| 18 | 1 | 0.0% | 100.0% |

Of 637 multi-buy tokens, time gap between 1st and 2nd buy:
- p25=1  **p50=9 blocks (~4s)**  p75=440

Size of 2nd buy relative to 1st (qi_bnb ratio):
- p25=0.70×  **p50=1.00×**  p75=1.00×

- **Add-up** (buy 2 > 1.2× buy 1): 59 (9.3%)
  - Avg P&L on these: $-2,228.27
- **Pull-down** (buy 2 < 0.8× buy 1): 201 (31.6%)
  - Avg P&L on these: $+21,675.36
- Roughly equal: 373 (58.6%)

**Single-buy (3,374 tokens) avg P&L: $+18,251.10**
**Multi-buy (539 tokens) avg P&L: $+20,045.67**
Multi-buy is **1.1× single-buy P&L**

**Conclusion (correcting initial read):** Multi-buy is **NOT** a dramatic P&L signal.
Multi-buy avg P&L is only **1.1× single-buy** ($+20,046 vs $+18,251) — basically the same.

Even more surprising: when D pulls down (buy 2 < 0.8× buy 1) the P&L is +$21,675/trade,
but when D adds up (buy 2 > 1.2× buy 1) the P&L is **−$2,228/trade** (negative!).

This means D's "scaling in" pattern is NOT what conventional wisdom suggests:
- The scout-then-commit narrative is false — D's big bets are SINGLE-SHOT at +3 blocks.
- When D adds up later, it's averaging-down on a losing trade (and it doesn't work).
- When D pulls down (smaller second buy), he's already winning and is just adding
  marginally — the position is already in profit and the small add-on doesn't change much.

**Practical implication:** Don't wait for D's "second buy" as a confirmation signal.
By the time the second buy comes, the trade is either already won (and we're late)
or already losing (in which case we'd add to a loser).

## 3. Routing audit — what contracts does D actually call?

Sample: 200 most-recent D BUY txs (200 successful, 0 failed)

| `to` (contract called) | Count | % |
|---|---|---|
| FOURMEME_HELPER3 | 200 | 100.0% |

Sample (first 10 unknowns inspected):
```
  0xa55d56afd00aef8b…  to=0x1de460f363af910f…  FOURMEME_HELPER3
  0xabac913aa17a6b3d…  to=0x1de460f363af910f…  FOURMEME_HELPER3
  0xcf9f5c8b91f425b3…  to=0x1de460f363af910f…  FOURMEME_HELPER3
  0xf1cd58a1d37b21c7…  to=0x1de460f363af910f…  FOURMEME_HELPER3
  0x82d046919e0d8c1f…  to=0x1de460f363af910f…  FOURMEME_HELPER3
  0x2c655def08ee5945…  to=0x1de460f363af910f…  FOURMEME_HELPER3
  0xb5175e02668236c7…  to=0x1de460f363af910f…  FOURMEME_HELPER3
  0x0fc7a4d9959ab435…  to=0x1de460f363af910f…  FOURMEME_HELPER3
  0x2c59b0c844a48c47…  to=0x1de460f363af910f…  FOURMEME_HELPER3
  0xd49ab7fc11f872ea…  to=0x1de460f363af910f…  FOURMEME_HELPER3
```

**BUYS — Direct fourmeme calls: 100.0%** (200 of 200 most-recent BUY txs)
**SELLS — Direct fourmeme calls: 100.0%** (200 of 200 most-recent SELL txs, audited separately)
**GMGN proxy calls: 0.0%**  ·  **PCS direct: 0.0%**  ·  **UNKNOWN: 0.0%**

This contradicts the earlier hypothesis that D uses GMGN's MEV-protected swap proxy.
Both his buys and sells go straight to `0x1de460f363af910f51726def188f9004276bf4bc`
(four.meme `tokenManagerHelper3`). No router, no aggregator, no GMGN proxy.

**Implication for our copy-bot:**
- The `to` field does NOT prove D submits via public mempool — D could still be
  pushing his tx through a private RPC (Flashbots Protect, BlockRazor, etc.). The
  `to` field is just the contract address D wants to call; the submission channel
  is invisible from on-chain data alone.
- BUT: had D been using GMGN's UI, the `to` would be GMGN's wrapper contract, not
  four.meme directly. So D is at minimum constructing the calldata himself (or with
  his own custom tooling) and calling the helper directly — NOT going through GMGN.
- Whether his pending tx hits the public mempool requires actually listening for
  it (set up a mempool watcher, see if his pending tx appears before inclusion).
  This is a 1-day infra project, NOT a chain-data question.

**To verify mempool visibility empirically:** subscribe to a public-mempool feed
(QuickNode `pendingTransactions`, blockNative, etc.), filter for `from = D`, log
any pending tx with its first-seen timestamp, then compare to inclusion timestamp.
If we see his pending tx before inclusion, public-mempool copy works. If never seen
until already mined, he's using a private RPC.

---
## Summary: corrected actionable rules for the perfect-D bot

1. **Best ex-post conviction signal**: D's first-buy SIZE in BNB. Top-25%-by-size
   trades earn $+73,608/trade vs bottom-25%'s $+119/trade — **617× higher EV**.
   But these big buys come at +3 blocks median. We need to detect/copy the BIG-size
   buys specifically, ignoring the small probes.

2. **Speed signal**: D's BIG buys are at +3 blocks median (1.4s post-launch). His
   small probes are at +26 blocks. The fastest D buys are also his most-conviction
   ones. Conversely, on tokens where D enters slowly, the trade tends to be smaller.

3. **NOT useful**: scout-vs-commit pattern. D rarely scales in (84.9% are single-buy)
   and when he does, the P&L doesn't improve materially.

4. **NOT useful for size prediction**: features in `features_mig` (holders_b5/10,
   pump_b3, has_kol_b3, prior_migs) — BIG and SML cohorts have nearly identical
   on-chain features. D's sizing edge is in something we don't capture (theme,
   pre-launch dev rel, off-chain signals).

5. **Routing**: D calls four.meme helper3 directly, not GMGN. We don't yet know
   if his submission channel is public or private mempool — that's an empirical
   question requiring a 1-day mempool-watcher experiment to answer.

## What this means for our retail bot

Three concrete options going forward:

**A. Ex-post copy at +1 block**: wait for D's confirmed buy, copy at +1 block. Mech-
anical $20-45/day backtest at retail size. Doesn't capture his sizing edge.

**B. Mempool front-run (pre-D buy)**: requires verifying D submits to public mempool.
If so, we can detect his pending tx ~100ms before inclusion and submit ours alongside.
Same-block fill, +0 latency. Could 4-5× the per-trade edge of option A.

**C. Predict D's interest pre-D**: detect tokens D will buy 1-2 blocks BEFORE he buys,
based on dev/theme/launch features. Hard problem (D's BIG-size predictor isn't in
our feature set). Long research project.

For an immediate-actionable improvement: **run option (B) verification for ~24h**
on QN free-plan WSS to determine whether D's txs hit public mempool. If yes, build
the front-run trader. If no, fall back to ex-post copy and accept the lower edge.