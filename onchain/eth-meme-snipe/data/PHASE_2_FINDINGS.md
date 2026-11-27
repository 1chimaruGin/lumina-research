# ETH Phase 2 findings — 2026-04-30

## Summary

The user's tip is **strongly validated**. Priority KOLs (A, C, D, I) are very active on
ETH memes, with multiple KOLs co-trading the same tokens within minutes of launch.

## Method

- Scan window: 30 days (216,000 blocks, ending ~block 24,988,476)
- Source: public ETH RPCs (drpc.org primary, publicnode.com fallback)
- Method: `eth_getLogs` with Transfer-event topic filter, scoped to each KOL wallet
- Total events: 6,461 (Transfer in/out across 4 KOLs in 30 days)
- Total scan time: 24 seconds

## Per-KOL activity (last 30 days)

| KOL | ETH balance | Tokens touched (≥3 swaps) | Daily rate | Status |
|---|---|---|---|---|
| **A** | 0 ETH | 467 | 15.6/day | hyperactive trader (cycles tokens, keeps no float) |
| **C** | 5.16 ETH | 245 | 8.2/day | very active |
| **D** | 12.80 ETH | 43 | 1.4/day | selective |
| **I** | 42.63 ETH | 27 | 0.9/day | most selective, biggest holder |

**Insight:** A's "0 ETH balance" was misleading — they're the most active trader, just keep
zero idle float. They cycle in/out of memes constantly.

## Co-trading patterns

Out of 693 tokens with ≥3 swaps total:
- **77 tokens** were touched by ≥2 priority KOLs
- **12 tokens** were touched by ≥3 priority KOLs (the high-conviction signals)
- 0 tokens by all 4 (KOL I being selective is the limiting factor)

### The 12 high-conviction tokens (≥3 KOLs in 30 days)

| Symbol | Name | KOLs | Swaps | Time launch→1st KOL buy |
|---|---|---|---|---|
| chloe | chloe | A,C,I | 44 | **24 sec** |
| hair dryer | hair dryer | A,C,D | 15 | **60 sec** |
| Muskism | Muskism | A,C,D | 16 | **72 sec** |
| LIFE | Curiosity & Adventure | A,C,D | 28 | **84 sec** |
| NICE | National Immigration and Customs Enforcement | A,D,I | 50 | **5.2 min** |
| SCAM | Scam Altman | A,C,I | 19 | **12.4 min** |
| KHLOE | khloe | A,C,D | 14 | **15.8 min** |
| SPLC | Stupid Propaganda Laboriously Created | A,C,D | 24 | **113 min** |
| SCAMMAN | Scam Altman | A,D,I | 25 | ~17 hr (already-pumped re-entry?) |
| Archangel | Saint Michael the Archangel | A,C,D | 60 | (launch not found in window) |
| UAP | Unidentified Anomalous Phenomena | A,C,D | 28 | (older token, KOLs returned) |
| PANDA | PANDA MAN | A,C,D | 10 | (older token, KOLs returned) |

## Comparison to BSC V3 KOL_RUSH signal

| | BSC | ETH |
|---|---|---|
| KOL pool | 207 curated | 4 priority (subset) |
| Threshold for "rush" | 8+ KOLs in 10 blocks | 3+ KOLs in any window |
| Launch-to-rush latency | 4.5s (10 BSC blocks) | 24s–15min (median ~few minutes) |
| Tokens per month meeting threshold | ~600 | 12 (out of 4 wallets, ≥3 KOL coverage) |

ETH has **far fewer signals per month** but each is potentially much higher quality
(priority KOLs are hand-curated, not bot-discovered).

## Implications for strategy

### Positives
- KOLs A, C, D, I are real, active, and converge on the same tokens
- Latency is achievable: 1-2 ETH blocks (12-24s) to enter after first KOL signal is realistic via WSS
- 12 high-conviction signals in 30 days = ~0.4/day. Adding ≥2-KOL pool gets us 77/30 = ~2.6/day.

### Concerns
- ETH gas: each entry+exit is ~$5-20 even at 5 gwei. At a 0.014 ETH ($50) position size,
  fees+gas could eat 20-40% of any pump.
- We don't yet know if these KOL entries WIN. This Phase 2 only proves they're TRADING,
  not that they're PROFITING.
- KOLs trade the same token several times (cycling). We have to differentiate "first entry"
  from later re-entries.

### Next step: Phase 3 — profitability backtest
For each of the 12 high-conviction tokens:
1. Pull full swap history from the LP (Uniswap V3 most likely)
2. Reconstruct price-vs-time
3. Simulate: buy at first KOL block (or at the 2nd/3rd KOL signal — the "rush moment")
4. Exit at SL/TP/trail
5. Account for ETH gas at realistic gwei levels
6. Compare to "buy random meme on launch" baseline

Only then will we know if there's a real edge.

## Files

- `data/kol_eth_activity.csv` — per-KOL ETH balance
- `data/kol_token_flow.csv` — per (KOL, token) swap counts + raw volume
- `data/kol_token_flow.jsonl` — raw 6,461 Transfer events (timestamps via blockNumber)
- `data/kol_tokens_identified.csv` — 693 tokens with name/symbol/decimals
- `data/kol_token_timeline.csv` — first-KOL-buy block per token
- `data/kol_token_launch.csv` — launch block (earliest Transfer) + delta to first KOL
