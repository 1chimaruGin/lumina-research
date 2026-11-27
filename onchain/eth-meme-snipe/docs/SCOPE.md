# SCOPE — what we're building, what we're NOT

## Goal

Find out if the same KOL-rush + dev-quality strategy that works on BSC four.meme
(V3.1: $187/day backtest at 0.03 BNB) also works on Ethereum mainnet for meme tokens.

## Core questions to answer (in order)

1. **Are the GOAT KOLs (A, C, D, I etc.) actually active on ETH?**
   - If yes, what's their typical entry mcap, position size in ETH?
   - If no, this whole project is moot.

2. **What are the dominant ETH meme launchpads / launch patterns?**
   - Direct Uniswap V2 pair creation by a dev → standard meme launch
   - Uniswap V3 pair (less common for memes, higher liquidity)
   - Pump.fun-equivalent on ETH? (Believer? Bernard? — verify, don't assume)
   - LP-locked launches via 3rd party (Unicrypt, Team.finance)
   - Direct router calls (no factory event) — would be missed by PairCreated scan

3. **Lifecycle:** What does the price action look like for the average successful
   ETH meme token? How long is the pump? How fast is the rug?

4. **Costs:** ETH gas at typical 5–20 gwei + 1% Uniswap fee per side.
   At 0.03 BNB ≈ 0.014 ETH (~$50 at $3500/ETH), is the math even possible?
   - If a typical meme pump is 3× and gas is $20 RT, we need
     $50 × (3 - 1) - $20 = $80 net per win. Gross 2× already required.
   - If gas spikes to 50 gwei, costs jump to $100+ RT — kills sub-$100 trades.

## What we will NOT do (explicit non-goals)

- ❌ Live ETH trader. Research only until we have OOS-validated edge.
- ❌ Mempool sniping. User has banned mempool from BSC due to credit cost; same constraint here.
- ❌ Bridge. We are NOT looking at bridging from BSC. Separate capital, separate wallets.
- ❌ Alt-L2s (Base, Arbitrum, etc.). ETH mainnet only for now.
- ❌ Staking, DeFi yield. Pure meme spot trading.

## Hypothesis

KOLs A, C, D, I (per user's tip) make daily profit on ETH memes. If true, the
"copy KOL early entry" mechanic should work — same as BSC. The unknowns are:
- Entry latency budget (12s blocks → much wider window)
- Cost feasibility (gas is 5-50× higher than BSC)
- Whether their ETH wallets are the SAME addresses as their BSC wallets

## Phase plan

### Phase 0 (now) — scaffolding ✓
- Folder structure, README, .env.example, KOL list extracted

### Phase 1 — verify KOL ETH activity (cheap, 1-2 hours)
- For each priority wallet (A, C, D, I), fetch last 50 normal txs from etherscan
- Count: how many are Uniswap V2/V3 swaps? Frequency? Avg ETH per trade?
- Decision gate: if any priority KOL has < 5 ETH-meme swaps in last 30 days → drop them from this project
- Output: `data/kol_eth_activity.csv`

### Phase 2 — pair scan (medium, full day)
- Pull Uniswap V2 PairCreated events for last 30 days where one token is WETH
- For each pair, pull first 100 swaps
- Mark swaps where the buyer is a priority KOL
- Compute: how often does a priority KOL appear in the first 30 swaps of a new WETH pair?
- Output: `data/eth_pairs_with_kol.csv`

### Phase 3 — backtest skeleton (medium, full day)
- For each pair where ≥1 priority KOL bought early, simulate entry at that block
- Use price = ETH-out per token-in from swap event
- Apply V3.1-equivalent exit (SL=30, TP=5×, hold=1000 ETH-blocks ≈ 3.3 hours)
- Adjust costs: gas $5–$20 RT
- Compare to no-strategy random-meme baseline

### Phase 4 — decision gate
- If backtest shows positive expectancy after gas: continue to live trader spec
- If not: archive findings, return to BSC focus

## DO-NOTS during research

- Do not write any code that signs transactions.
- Do not write any code that connects a wallet to a router.
- Keep all RPC interactions read-only (eth_call, eth_getLogs, eth_getTransaction*).
