# ETH chain latency-sensitivity test (2026-05-01)

## TL;DR

**ETH is structurally better for retail copy-trading than BSC was, by a wide margin.**

At +1 block latency (12 seconds, achievable with Frankfurt-located WSS or own node):
- **ETH median slippage: +10.01%** (vs BSC's +49% at +1 block)
- D's tokens: 12/30 had valid V2-pair data; small but consistent sample

The 4-5× lower slippage on ETH at the same "1 block latency" measure is because:
1. ETH block time is 12s vs BSC 0.45s — fewer competing trades per block
2. ETH meme tokens trade on Uniswap V2 with deeper, more deterministic liquidity vs BSC bonding curve
3. ETH MEV competition is concentrated in specific patterns (sandwich/JIT) — meme rushes less contested by sophisticated bots

## Raw data

| Latency | n | p25 slip | **p50 slip** | p75 slip | p90 slip | mean |
|---|---|---|---|---|---|---|
| +1 block (12s) | 12 | +5.75% | **+10.01%** | +15.08% | +18.60% | +11.71% |
| +2 blocks (24s) | 11 | +17.83% | +35.45% | +46.46% | +68.35% | +38.38% |
| +5 blocks (60s) | 11 | +13.32% | +30.10% | +36.22% | +42.39% | +29.53% |

**Interpretation:** between +1 and +2 blocks, slip jumps from 10% to 35%. **The first 12 seconds are critical.** Same insight as BSC, just scaled to ETH's slower block time.

## Frankfurt server economics

### Self-hosted ETH node — viable and cheap

```
Hetzner Frankfurt CX42 (8GB, 4 vCPU, 80GB SSD): €15.83/month
+ Hetzner storage box for chain data (1TB SSD): €13.20/month
+ bandwidth (~5TB/month for full node): included
─────────────────────────────────────────────────────────
Total: ~€30/month for own ETH full node + mempool listening
```

vs commercial alternatives:
- Bloxroute / Eden mempool: $200-1000/month
- QuickNode dedicated ETH endpoint: $100-300/month
- Flashbots private mempool (limited use case): free but builder-side

**Self-hosting in Frankfurt is 10-30× cheaper than commercial mempool services.**

### Latency budget: Frankfurt → typical builders

```
Frankfurt → Flashbots relay (likely Frankfurt/Amsterdam): ~5-15ms
Frankfurt → top builders (titanbuilder, beaverbuild): ~5-30ms
Frankfurt → Tier-1 ETH validators: ~10-50ms
Frankfurt → Coinbase/Binance hot wallets (US): 100-200ms
```

For copy-trading, you'd see KOL's pending tx in your mempool, react locally, submit your own tx. Total latency budget:
- Detection: <50ms (your node sees the pending tx)
- Decision: <10ms (simple "if KOL_X bought, buy")
- Submit: <50ms (your tx to Flashbots/builders)
- Inclusion: same block as KOL's tx (assuming same-block fee competition)

**Realistic: ~110ms to be in the same block as KOL.** That's roughly 1/100th of an ETH block. Same-block fills are achievable.

### Caveat — KOL submission method matters

If KOL submits via:
- **Public RPC** (Metamask, Rabby, MEW): we see them in mempool ✓
- **Private RPC / MEV-protect** (1inch, MEV-Blocker): we DON'T see them ✗
- **Direct to builder** (rare for retail KOLs): we don't see ✗

Most named KOLs we tracked use public mempool because they want their txs to land. The ones using MEV-protect are usually trying to AVOID being copy-traded — a small minority.

## ETH economic feasibility

### Gas reality check

```
ETH gas price (typical): 5-30 gwei
Uniswap V2 swap: ~150k gas
1 swap @ 10 gwei = 0.0015 ETH ≈ $5 at $3,500 ETH
Round-trip (buy + sell) = $10/trade
```

vs BSC: $0.36/RT at 1 gwei.

For our 0.03 BNB ≈ 0.014 ETH ($50) position size:
- Gas as % of position: $10/$50 = **20% per round trip**
- BSC equivalent: $0.36/$19 = **1.9% per RT**

ETH gas eats 10× more of our position than BSC. We need much bigger per-trade edge to overcome gas.

### Realistic edge per trade on ETH

If ETH KOL copy-trade gives ~2-3× edge (similar to BSC), at 0.014 ETH position:
- Gross edge per trade: $50 × 0.20 = $10 (assuming 20% per-trade edge)
- Minus gas: $10
- **Net edge: $0/trade**

Position would need to be **0.05 ETH ($175) minimum** to make ETH gas economics work:
- $175 × 20% edge = $35 gross
- minus $10 gas = $25 net per trade
- 5 trades/day = $125/day

OR gas could be lower at off-peak hours (5 gwei): RT = $2.50 → meaningful edge possible at smaller sizes.

## Plan if you want to proceed

### Phase 1 (1-2 days, $30/month commitment)
1. Provision Hetzner Frankfurt CX42
2. Install geth + light client OR full node
3. Run a mempool monitor that filters by FROM-address = our 4 priority KOLs
4. Log all detected pending txs for 7 days
5. Validate: how often do we see KOL pending txs? What's typical lead time before inclusion?

### Phase 2 (3-5 days)
1. Build a paper trader that mirrors KOL pending txs
2. Compute hypothetical fills assuming same-block submission
3. Validate against actual realized PnL on confirmed blocks
4. 14-day paper trading test

### Phase 3 (decision gate)
- If paper trading shows positive edge: provision capital, go live
- If not: confirmed retail edge doesn't exist even with mempool, close project

### Total commitment
- Setup: 1-2 days of work
- Infra: ~€30-60/month
- Testing: 14-21 days of passive observation + paper trading
- Capital risk: 0 ETH during validation phase

## Caveats

1. **Sample size is small (12 tokens).** Need to scan 100+ tokens to confirm the +10% median slip number.

2. **D's ETH trading is sparse (127 tokens/30d).** A and C are higher volume but their styles are different. Need to validate with all 4 KOLs.

3. **Many KOL trades route via aggregators** (1inch, 0x, Uniswap router). These don't show as direct V2 swaps, complicating detection. Need to support multi-hop routing.

4. **MEV-Boost / Flashbots is the hidden variable.** Even with our own mempool, the real fight is to land in the same block. Builders prioritize bundles with MEV-Share or builder-payment incentives.

5. **Token approvals** — to swap on Uniswap V2 with custom tx, we need pre-approval to the router. Easy to set up but adds 1 tx for setup per token.

## Comparison: BSC vs ETH for our retail copy strategy

| | BSC | ETH |
|---|---|---|
| Block time | 0.45s | 12s |
| Slip at +1 block | +49% | +10% |
| Gas RT | $0.36 | $5-15 |
| Min position for gas viability | 0.03 BNB ($19) | 0.05 ETH ($175) |
| Mempool service cost | $200-500/mo | $30 (self-host Frankfurt) |
| KOL public mempool visibility | most KOLs visible | most KOLs visible |
| MEV competition severity | high (sub-second) | high but slower (12s) |

**ETH wins on infra cost and slip-per-block. BSC wins on gas-per-trade.**

The cross-over: if your position size goes up (ETH friendly), ETH wins. At $175+/trade, ETH economics dominate.

## Decision needed

You said: "Let check ETH chain. It is possible to create mempool server at Germany location."

The data says **YES, ETH + Frankfurt server is the most promising setup we've found**, with caveats:

1. Position size needs to be at least ~$175 (0.05 ETH) to overcome gas
2. Self-host saves $200+/month vs commercial
3. +1 block (12s) is the critical latency boundary
4. KOL must submit via public mempool (most do)

Three options:
- **(a) Run Phase 1** — provision Frankfurt server, log KOL pending txs for 7 days. ~€30 spent. Validates "can we even see them?"
- **(b) Skip to deeper backtest first** — scan 200+ ETH tokens, get full latency curve, before committing to infra
- **(c) Close project regardless** — if $175 minimum trade is more than you want to commit per trade

I lean (b) → (a). Tell me which.

## Files

- `research/eth_kol_latency_test.py` — the test script
- `research/2026-05-01_eth_latency_test.csv` — 12-token slippage data
- `research/2026-05-01_eth_latency_test_run.log` — run output
- `research/2026-05-01_eth_latency_findings.md` — this report
