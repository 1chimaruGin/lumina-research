# four.meme mcap Formula Investigation — Handoff Document

**Date:** 2026-04-22  
**Project:** LuminaV2 / BSC four.meme KOL sniper  
**Goal:** Find the correct mcap formula that matches GMGN.ai's displayed BNB mcap values for four.meme bonding curve tokens.

---

## 1. Background

The pipeline (`tools/fetch_prices_moralis.py`) computes `entry_mcap_bnb` using a hardcoded formula:

```python
VIRTUAL_BNB = 4.34
mcap_bnb = (VIRTUAL_BNB + totalFunds / 1e18) ** 2 / VIRTUAL_BNB
```

This is also mirrored in `bsc-analyzer/bench/kol_monitor.cpp`:
```cpp
static constexpr double VIRTUAL_BNB = 4.34;
mcap_bnb = (VIRTUAL_BNB + funds_bnb)^2 / VIRTUAL_BNB  // for USD display
// BUT: ts.mcap_bnb = batch_results[i].funds_bnb  (!! actually stores raw funds, not formula)
// AND: curr_mcap = curve.last_price_raw / 1e9 * qp  (for position tracking)
```

**The problem:** None of these match GMGN. We need the correct formula.

---

## 2. GMGN Ground Truth (user-verified)

| Token | Quote | initial (BNB) | entry (BNB) | ATH (BNB) | grad (BNB) |
|-------|-------|--------------|------------|----------|-----------|
| `0xcd35adece8f084d2f23646c6afed89d6e59f4444` | BNB | 8.784 | ~9.5 | 10.28 | 90 |
| `0xab12ff158d8d3ea748675fa4a5a481a801ff4444` | USD1 | 7.145 | — | 10.43 | 95.34 |
| `0x444433ef...` | BNB | 16.12 | ~18 | 36.05 | 250 |
| `0x444445e7...` | BNB | ~16.62 | ~17.27 | 18.7 | 250 |

---

## 3. Key Contracts

| Contract | Address | Role |
|----------|---------|------|
| TOKEN_MANAGER_HELPER3 | `0xF251F83e40a78868FcfA3FA4599Dad6494E46034` | `getTokenInfo(address)` selector `0x1f69565f` |
| PROXY_MANAGER | `0x5c952063c7fc8610ffdb798152d69f0b9550762b` | Handles all trades, emits events |
| BNB-pair factory | `0xb5afc2f8836682afd5a711ad555e7fd55ec38a20` | Emits creation event for BNB-pair tokens |
| USD1-pair factory | `0x0bfbcf9fa4f9c56b0f40a671ad40e0805a091865` | Emits creation event for USD1-pair tokens |
| USD1 stablecoin | `0x8d0d000ee44948fc98c9b98a4fa4921476f08b0d` | Quote token for USD1-pair |
| QuickNode RPC | `$QUICKNODE_BSC_RPC_URL` | BSC RPC |

**Event topics:**
- TokenPurchase: `0x7db52723a3b2cdd6164364b3b766e65e540d7be48ffa89582956d8eaebe62942`
- TokenSale: `0x0a5575b3648bae2210cee56bf33254cc1ddfbc7bf637c0af2ac18b14fb1bae19`
- Creation event: `0x396d5e902b675b032348d3d2e9517ee8f0c4a926603fbc075d3d282ff00cad20` (PROXY_MANAGER)

---

## 4. getTokenInfo Word Layout (12 words, confirmed)

```
word[0]  = status (0=not init, 2=active on curve, other=graduated)
word[1]  = unknown
word[2]  = quote token (0x00...00 = BNB, non-zero = BEP20/USD1 address)
word[3]  = lastPrice_raw  ← key field, updates per trade
word[4]  = 100 (fee bps = 1%)
word[5]  = unknown
word[6]  = launch timestamp (unix seconds)
word[7]  = tokenReserve (token wei in bonding curve pool)
word[8]  = totalSupply (800M × 1e18 token wei)
word[9]  = totalFunds (cumulative quote in pool — BNB wei or USD1 wei)
word[10] = maxFunds (graduation fund cap — 18 BNB for 90-grad, 50 BNB for 250-grad)
word[11] = unknown (possibly liquidity_added flag)
```

**Note:** The C++ `decode_get_token_info_return` reads:
- `funds_bnb` = `word_from_end(2)` = word[10] (maxFunds!) ← **likely a bug**
- `max_funds_bnb` = `word_from_end(1)` = word[11]
- `last_price_raw` = `word[3]` (correct)
- `is_bnb_quote` = word[2] == all zeros

---

## 5. TokenPurchase / TokenSale Event Layout (8 words in data)

```
word[0] = token address (zero-padded 20 bytes)
word[1] = buyer/seller address
word[2] = lastPrice_raw  ← SAME value as getTokenInfo word[3] after this trade
word[3] = tokensOut (tokens received, token wei)
word[4] = amountIn (BNB or USD1 wei paid to pool, net of fee)
word[5] = fee (1% of amountIn, wei)
word[6] = tokenReserve after trade (token wei)
word[7] = totalFunds after trade (cumulative, BNB or USD1 wei)
```

---

## 6. On-Chain Data for Ground Truth Tokens

### Token `0xcd35ad` — BNB pair, 90-BNB grad

Creation TX: `0x4afd9fb34c8a7f40f7020ad9d05094fec804964a3fedafd7a6509fe850218b54`  
Block: 74049206 (Jan ~4, 2026)

**getTokenInfo at block 74049206 (first trade, end-of-block state):**
```
word[3] lastPrice_raw = 6,698,717,456   → /1e9 = 6.6987 BNB
word[7] tokenReserve  = 720,162,932 tokens
word[8] totalSupply   = 800,000,000 tokens
word[9] totalFunds    = 0.495050 BNB
word[10] maxFunds     = 18.000000 BNB
```

**getTokenInfo at block 74049219 (PEAK):**
```
word[3] lastPrice_raw = 7,720,979,185   → /1e9 = 7.7210 BNB
word[9] totalFunds    = 0.985149 BNB
```

**Individual trade events in [74049206..74049219]:**
```
blk=74049206 BUY  F=0.4950BNB  LP/1e9=6.6987  mcap_LP=6.70 BNB
blk=74049207 BUY  F=0.5941BNB  LP/1e9=6.8994  mcap_LP=6.90 BNB
blk=74049209 SELL F=0.4950BNB  LP/1e9=6.6987  mcap_LP=6.70 BNB
blk=74049219 BUY  F=0.9851BNB  LP/1e9=7.7210  mcap_LP=7.72 BNB  ← "peak"
```

**GMGN says: initial=8.784, ATH=10.28. All LP/1e9 values are ~31% LOWER.**

**Computed virtual reserve:**
- V from xy=k = totalFunds × tokenReserve / (totalSupply - tokenReserve) = **4.34 BNB** (matches pipeline constant!)
- V from golden ratio = maxFunds × (3−√5)/2 = 18 × 0.382 = **6.875 BNB**
- V from golden ratio gives correct graduation: (6.875+18)²/6.875 = 90 BNB ✓

**Creation tx total supply:** 1,000,000,000 tokens (1B, not 800M!)  
(200M go somewhere else — LP lock or dev allocation)

### Token `0xab12ff` — USD1 pair, 95.34-BNB grad

Creation TX: `0xfb0e19d3c95c8ffd13ada622cd2ed956f40e3aa0b37cbba06821255b7b7659d2`  
Block: 74054851

**getTokenInfo at block 74054851 (first trade):**
```
word[2] quote = 0x8d0d000ee44948fc98c9b98a4fa4921476f08b0d (USD1)
word[3] lastPrice_raw = 5,226,028,677,326  → /1e9 = 5226.03 USD
word[9] totalFunds    = 693.069 USD1
word[10] maxFunds     = 12,000.000 USD1
```

**Event data for first trade:**
```
blk=74054851 BUY  F=693.07 USD1  LP/1e9=5226.03  
  → 5226.03 / 731.4 = 7.149 BNB  ← MATCHES GMGN initial=7.145 ✓
```

**USD1-pair factory event** (from `0x0bfbcf9fa4f9c56b0f40a671ad40e0805a091865`):
```
topic[1] = USD1 token address
topic[2] = meme token address
topic[3] = 100  ← key parameter (migration tier?)
```

---

## 7. Formula Discoveries

### CONFIRMED: USD1-pair formula
```
mcap_bnb = event.lastPrice_raw / 1e9 / BNB_price_at_block
```
- BNB price at Jan 2026 blocks ≈ **$731** (NOT $600 as hardcoded in pipeline)
- Verified: 5226.03 / 731.4 = 7.149 ≈ 7.145 GMGN ✓

### UNRESOLVED: BNB-pair formula
```
event.lastPrice_raw / 1e9 = 6.699 BNB  (at first trade)
GMGN shows:                   8.784 BNB
Ratio:                         1.311x  (31% off, not constant)
```

**Things tried that DON'T work for BNB pair:**
- `lastPrice_raw / 1e9` → 6.699 (31% low)
- `(VIRTUAL_BNB=4.34 + F)² / VIRTUAL_BNB` → 5.39 (38% low)  
- `(VIRTUAL_BNB=6.875 + F)² / VIRTUAL_BNB` → 7.90 (10% low)
- `(V_computed + F)² / V_computed` → 5.51 (37% low)
- `lastPrice_raw / 1e9 × totalSupply_1B / totalSupply_800M` → 8.37 (5% low, closest yet!)
- `lastPrice_raw × totalSupply / 1e27` → 5.36

**Best candidate not yet confirmed:**
```
mcap_bnb = lastPrice_raw / 1e9 × (1B / 800M)
         = lastPrice_raw / 1e9 × 1.25
```
At first trade: 6.699 × 1.25 = **8.374 BNB** (vs GMGN 8.784, still 4.7% off)  
At peak: 7.721 × 1.25 = **9.651 BNB** (vs GMGN 10.28, 6.1% off)

Not exact. Still searching.

### CONFIRMED: Graduation mcap = 5 × maxFunds
```
grad_mcap_bnb = 5 × maxFunds_bnb
  → 5 × 18 = 90 BNB ✓
  → 5 × 50 = 250 BNB ✓
```

### CONFIRMED: Virtual reserve from maxFunds
```
V = maxFunds × (3−√5)/2 ≈ maxFunds × 0.382
```
This V gives: `(V + maxFunds)² / V = 5 × maxFunds` exactly (graduation mcap formula).

---

## 8. Current State of Pipeline Code

### `tools/fetch_prices_moralis.py`
- Uses hardcoded `VIRTUAL_BNB = 4.34`
- Formula: `mcap_bnb = (VIRTUAL_BNB + totalFunds/1e18)^2 / VIRTUAL_BNB`
- Uses `BNB_PRICE_USD = 600` for USD1 pairs (WRONG, should be ~$731 for Jan 2026)
- Reads `totalFunds` from event `word[7]` and `tokenReserve` from event `word[6]`

### `bsc-analyzer/bench/kol_monitor.cpp`
- Position tracking: `curr_mcap = curve.last_price_raw / 1e9 * qp` (USD)
  - For BNB pair: `qp = bnb_price_usd`
  - For USD1 pair: `qp = 1.0`
- Entry mcap: `mcap_at_buy = curve.last_price_raw / 1e9 * quote_price` at KOL buy block
- `ts.mcap_bnb` field actually stores `funds_bnb` (raw pool balance), not formula result

### `bsc-analyzer/src/net/rpc_client.cpp`
```cpp
// decode_get_token_info_return():
out.last_price_raw = word_double_abs(3);     // word[3]
out.is_bnb_quote   = (word[2] == all zeros)  // word[2]
out.funds_bnb      = word_double_from_end(2) / 1e18;  // word[-2] from end
out.max_funds_bnb  = word_double_from_end(1) / 1e18;  // word[-1] from end
// Note: if 12 words, word[-2]=word[10]=maxFunds, word[-1]=word[11]=unknown
// This may be reading maxFunds into funds_bnb (possible bug!)
```

---

## 9. Key Observations Still Unexplained

1. **Why is BNB-pair `lastPrice_raw / 1e9` ~31% lower than GMGN's mcap?**
   - For USD1-pair it matches exactly. For BNB-pair it consistently doesn't.

2. **Creation total supply = 1B tokens, but bonding curve has 800M.** Where do the other 200M go? Does this affect the mcap calculation?

3. **USD1-pair factory event has `topic[3] = 100`.** What does this mean? Is it the migration tier? Does it encode graduation parameters?

4. **BNB-pair factory event** (`0xb5af...`) has `data word[0] = 4702970297029703 ≈ 0.0047 BNB`. Significance unknown.

5. **GMGN's "initial" for BNB pair = 8.784** is shown BEFORE any user trades (token created and dev buys happen in same block 74049206, so GMGN must compute initial from bonding curve parameters, not trade events). But no on-chain word contains 8.784 directly.

---

## 10. Files Created This Session

```
tools/diagnose_mcap.py           — dump all getTokenInfo words at specific blocks
tools/mcap_formula_test.py       — empirical formula test vs GMGN ground truth
tools/find_creation_event.py     — search creation tx logs for mcap parameters
tools/decode_creation_tx.py      — full decode of creation tx logs
tools/verify_tokens.py           — earlier version, tests formula candidates
tools/fetch_prices_moralis.py    — MAIN pipeline file (needs fixing)
```

---

## 11. Next Steps

1. **Read ALL 12 words of getTokenInfo** at pre-trade and first-trade blocks — especially word[1], word[4], word[5], word[11] which haven't been identified yet. One of them might encode the INITIAL mcap used by GMGN.

2. **Look at the four.meme frontend** or their API to understand how they compute "initial mcap" before any trades.

3. **Cross-check more tokens** from `data/weekly/2026-W16/dump_prices.csv` — get their `lastPrice_raw` at `first_trade_block` and compare to `entry_mcap_bnb` in the CSV (which uses formula with V=4.34). Find the actual relationship.

4. **Fix `rpc_client.cpp` possible bug**: `funds_bnb` reads from word[-2] which may be maxFunds, not totalFunds.

5. **Try: `mcap_bnb = lastPrice_raw / 1e9 × totalSupply_1B / curveSupply_800M`** — best candidate so far (4.7% off). Needs verification against more tokens.

6. **For USD1 pair**: Fix `BNB_PRICE_USD` in pipeline — use historical price from PancakeSwap V2 WBNB/USDT at the trade block, not hardcoded $600.

---

## 12. RPC Endpoint

```
$QUICKNODE_BSC_RPC_URL
```

---

## 13. The Core Mystery (Summary)

For **USD1-pair** tokens: `mcap_bnb = lastPrice_raw_from_event / 1e9 / BNB_price` ← **WORKS** ✓

For **BNB-pair** tokens: **unknown formula** — `lastPrice_raw / 1e9` is consistently 31% lower than GMGN. No standard bonding curve formula (constant product, linear, etc.) with any V value matches BOTH the initial AND ATH mcap simultaneously using the actual on-chain totalFunds values.

The most likely explanation: GMGN reads the initial mcap from a **bonding curve parameter set at token creation** (possibly a "virtual price" or "launch mcap" configured by the deployer), NOT from any trade event. This parameter is not obviously visible in the 12-word getTokenInfo return. The 1B vs 800M token supply discrepancy may be the key — perhaps four.meme uses 1B for mcap calculation while only 800M are on the bonding curve.
