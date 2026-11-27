# dclone_snipe — KOL D imitation strategy at retail scale

Sister project to `launchpad-snipe/` (V3 BSC fourmeme).
Goal: replicate KOL D's BSC trading style at LOW gwei + LOW position size.

## The motivation

KOL D made **+76,836 BNB ($49.2M, ~$101k/day)** on BSC fourmeme over 487 days.
But D's playbook needs:
- 90 gwei gas to win priority (we use 1 gwei)
- 0.68 BNB median position (we use 0.03 BNB max)
- Block-9 entry latency (we realistically achieve block 10–15)

We can't compete with D on speed or size. But D's EDGE PER TRADE is +18.5%, and
D leaves a long tail of slower / smaller opportunities on the table. **Can we
extract a fraction of that edge with low-cost retail constraints?**

## Strategy contract (different from V3)

| | V3 (`launchpad-snipe/`) | dclone (this folder) |
|---|---|---|
| Pool | A_elite tier (1,458 tokens / 487d) | **B_proven + C_active (3,723 tokens)** |
| Entry block | 10 | 10–15 (slower OK with low gas) |
| Hold | 1000 blocks (~7.5min) | **target ~50–200s like D** |
| TP | 5× cap | **ladder: 33% at +30%, 33% at +60%, 34% at +120%** |
| SL | 30% | **20% (D's tight discipline)** |
| Size | 0.03 BNB | 0.03 BNB |
| Gas | 1 gwei | 1 gwei |

V3 and dclone target **non-overlapping pools**. They can run in parallel as separate
income streams. V3 backtests $187/day; dclone target is $30–120/day.

## Why this should work at retail gwei

D pays ~90 gwei × ~280k gas × 2 tx ≈ 0.05 BNB ($32) per round trip. They need
+18.5% edge to net ~$48 per trade.

We pay ~1 gwei × ~280k × 2 ≈ 0.00056 BNB ($0.36) per RT. Even if we capture only
half D's edge (+9% per trade) at 0.03 BNB position, that's:

```
$0.03 BNB × $640 × 0.09 - $0.36 gas = $1.36 net per trade
```

D's rate is 8.6 tokens/day. If we hit half (4 trades/day with our latency budget),
that's $5.5/day pure edge. With higher selectivity we can boost edge per trade.

## Status

- [ ] Phase A — backtest D's filters at our cost model
- [ ] Phase B — sweep entry block / KOL_RUSH threshold / SL / TP ladder
- [ ] Phase C — OOS validation (split first/second half of 487-day window)
- [ ] Phase D — IF positive: build live trader, deploy with PARTIAL_LADDER toggle
- [ ] Phase E — IF positive: imitation-learning RL agent on D's 4,203 labeled trades

## Layout

```
dclone-snipe/
├── README.md
├── docs/
│   └── DESIGN.md           strategy spec, decisions, why-not log
├── tools/
│   └── backtest_dclone.py  main backtest harness
└── data/                   results, OOS splits, preview tables
```

## Key constraint reminders

- **Position size: 0.03 BNB max per trade** (user constraint)
- **Gas: 1 gwei (~$0.36/RT)** — we cannot bid higher
- **No mempool sniping** — already banned (BSC user constraint)
- **Chinese-named tokens are valid** — KOLs trade them too. The English-keyword
  theme analysis from earlier missed these. For dclone, we use NUMERICAL features
  (KOL count, holders, mcap, age) so this is moot for backtest, but live UI should
  not filter on language.

## Independence from V3

V3 keeps running on `launchpad-snipe/tools/live_paper_trade.py`.
dclone gets its OWN paper trader if backtest validates. No code shared until then.
