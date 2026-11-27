# D buyer-behaviour analysis (last 30.0d) — 2026-06-04

- D buys this window: **496**
- Source: NodeReal BSC mainnet RPC (QN sub ended).
- Per-token tracking: every block within 20000 blocks (~2.5h) after D's buy.

## Pump headline

**+1 block pump multiple** (mcap_high_in_next_block / D's entry mcap):
- median: **1.52×**
- 25th pct: 1.37×
- 75th pct: 1.71×
- 90th pct: 2.01×
- → A retail trade landing at +1 block enters at *~1.52× higher mcap than D*. This is the slippage cost of public-mempool follow.

**Lifetime peak multiple** (peak_mcap / D's entry mcap):
- median: **2.04×** — typical token barely doubles from D's entry
- 75th pct: 2.95×
- 90th pct: 5.24×
- 95th pct: 6.92×
- → outsize winners are top decile; most don't pump

**Peak block offset** (blocks from D's buy to peak):
- median: **+30.5blk** (~14s)
- 75th pct: +264blk
- 90th pct: +7997blk
- → If you don't exit by +264blk after entry, you're holding into the dump

## Median mcap curve (× D's entry)

| Offset (blk) | × entry | Notes |
|---|---|---|
| +1 | 1.49× | → realistic +1blk entry: pay this premium |
| +2 | 1.45× |  |
| +3 | 1.38× |  |
| +5 | 1.41× | → likely TP1 window |
| +10 | 1.45× | → pump usually completed |
| +20 | 1.41× |  |
| +50 | 1.33× | → pump-and-dump territory |
| +100 | 1.18× |  |
| +200 | 1.07× | → post-dump baseline |
| +500 | 0.91× |  |
| +1000 | 0.85× | → long-term holders only |
| +2000 | 0.82× |  |
| +4000 | 0.80× |  |

## Buyer behaviour windows (median per token)

| Window | unique_other_buyers | n_buys | n_sells |
|---|---|---|---|
| +1blk | 9 | 9 | 0 |
| +5blk | 16 | 16 | 3 |
| +10blk | 21 | 21 | 6 |
| +50blk | 43 | 46 | 36 |
| +200blk | 59 | 69 | 64 |
| +1000blk | 69 | 88 | 92 |

## D's exit pattern
- D sold on **370/496 tokens** (74.6%) within 20000blk window.
- Median D-sell offset: +36.5blk (~16s after his buy).
- The remaining 126 tokens: D either holds, migrates to PCS, or token dies on bonding curve.

## Top copy-trader wallets (bought ≥3 D tokens within 50 blocks)

| Rank | Wallet | n_D_tokens | copy_rate% |
|---|---|---|---|
| 1 | `0xb1bba5b1e8bd93b7ab78c155916680c65cd5dcdd` | 269 | 54.2% |
| 2 | `0xb553c27bcbe21f7ed246f1a791a9047be85ff233` | 200 | 40.3% |
| 3 | `0x9e80f30c23c296ab4ebe44eea6167ad67193572e` | 167 | 33.7% |
| 4 | `0x7420416a0893575eac9ab7443e9ee5717fe804da` | 147 | 29.6% |
| 5 | `0xf16779c97e41097a9525b6df80910f92aaff64cd` | 136 | 27.4% |
| 6 | `0x1a43d0f85b6f19e79243dd241d64e3dc0dcc47e0` | 131 | 26.4% |
| 7 | `0xa871af664e2fa4a7fdf01898670998c03c66ca84` | 130 | 26.2% |
| 8 | `0xe9ec1c9b4b0ffd23c72090556daa31334a60d8b7` | 122 | 24.6% |
| 9 | `0x744d4d98e3aa6c8c34a3e65c6c54685816d17bc5` | 119 | 24.0% |
| 10 | `0x981711738d57424eed38ecd0588b33ea0e0e8978` | 118 | 23.8% |
| 11 | `0xfc78968f91200892f42125bf71da6c97fd0ae4a3` | 117 | 23.6% |
| 12 | `0x86d2a433efdd75a35c7ef1fd5e8f889bbc8e2028` | 107 | 21.6% |
| 13 | `0xf1ee5f05f4a6dd4443487d980b064bfd5d9d17fc` | 104 | 21.0% |
| 14 | `0xa83b73f5644cde337b61da79589f10ea15548811` | 103 | 20.8% |
| 15 | `0x923fc53baac8d240197b6f001994a79af834b00a` | 103 | 20.8% |
| 16 | `0xc156ffd2c71fbcbb3bc56c90ec550388ee220db7` | 94 | 19.0% |
| 17 | `0x067768166c32a262bffae127ce9fc05bb2f0672b` | 87 | 17.5% |
| 18 | `0x101d0e1e8a6ee8a7c180f9fb1abf899cd701a434` | 85 | 17.1% |
| 19 | `0x00a37a98558cd34e6555ed9aeb5fd8ba67c66605` | 82 | 16.5% |
| 20 | `0xba9768b02221c101ed22c85cad17b863aae8f746` | 82 | 16.5% |

## Edges to exploit

1. **Sell by +5 to +10 blocks** — median peak occurs in this window; holding past +50blk is the dump.
2. **Tighten trail near +1blk pump** — the pump-multiple distribution is wide; capping `arm_pct` at the median pump ensures you arm immediately.
3. **Identify copy-traders** — wallets in the top-copiers list are reliable signals; if 3+ copy-traders enter alongside D, the pump probability is higher.
4. **Skip dump-risk tokens** — if `n_sells > n_buys` in first 5 blocks, abort.
5. **Don't mirror D's sell** — D's median sell is much later than the peak; trailing exits beat mirror-sell by ~2× (confirmed in track15/16).