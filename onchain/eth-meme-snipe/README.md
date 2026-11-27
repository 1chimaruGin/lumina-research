# ETH meme token exploration

Sister project to `launchpad-snipe/` (BSC four.meme). Scope:
- **Chain:** Ethereum mainnet
- **Targets:** ETH-side meme tokens — Uniswap V2/V3 launches, ETH-side launchpads
- **Why now:** KOLs A, C, D, I observed making large daily profit on ETH (April 2026)
- **Status:** RESEARCH SCAFFOLDING. No backtest, no live trader yet.

## Layout

```
eth-meme-snipe/
├── README.md            this file
├── .env.example         RPC + WSS placeholders (copy to .env, fill in)
├── tools/               scanner scripts (Uniswap PairCreated, KOL tracker)
├── data/                local CSVs / parquet caches
├── kol_wallets/
│   └── eth_kols.json    curated list — same wallets as BSC, EVM addresses match
└── docs/
    └── SCOPE.md         what we're building, decisions, gotchas
```

## Key differences from BSC

| | BSC (`launchpad-snipe/`) | ETH (this folder) |
|---|---|---|
| Block time | 0.45s | ~12s (27× slower) |
| Gas (typical) | 1 gwei (~$0.37/tx) | 5–50 gwei (~$2–20/tx) |
| Launchpads | four.meme bonding curve | Uniswap V2/V3 direct, plus various meme launchpads |
| Liquidity model | Bonding curve, $50k migration | Direct ETH-pair LP from creation |
| Mempool | QuickNode pending OK | More competitive, MEV-heavy |
| Snipe latency | ~0.5–2s achievable via WSS | ≥ 1 block (12s) realistic |

**Implication:** the V3 KOL-rush + A_elite strategy may NOT port directly. ETH's slower
block time + higher gas means TP/SL/hold parameters need re-fitting. KOL_RUSH-style
detection (8 KOLs in 10 blocks) on ETH = 8 KOLs in 120 seconds — much wider window.

## Next steps (in order)

1. Configure `.env` with a QuickNode ETH RPC + WSS endpoint
2. Build `tools/scan_uniswap_pairs.py` — pulls Uniswap V2/V3 `PairCreated` events
3. Build `tools/scan_kol_buys.py` — for each pair, scan early swaps and flag KOL wallets
4. Build a feature table mirroring BSC: per-pair `kol_count_b10` (in ETH-blocks ≈ 2 minutes)
5. Backtest equivalent of V3 strategy with ETH-tuned params
6. Only then consider a live trader

## Don't do yet

- ❌ Don't write a live trader
- ❌ Don't import live_paper_trade.py from BSC — block time + gas make it wrong
- ❌ Don't assume ETH meme tokens have the same lifecycle/decay shape as BSC bonding-curve tokens

## How this project relates to BSC trader

- **Independent** — V3 paper trader on BSC keeps running unchanged
- **Shared:** the 207-wallet curated KOL list. EVM addresses are chain-agnostic, so
  the same wallets that buy on BSC may buy on ETH from the same address.
- **NOT shared:** ClickHouse `lumina` schema is BSC-specific. ETH gets its own table
  prefix (e.g., `lumina_eth.*`) when we get to data ingest.
