# Track 6: SNIPER_CONSENSUS backtest — 2026-05-15

Enter when the Nth independent smart-sniper (Track 2 set) buys a
fresh token within 10 blocks of creation; entry +1 block
after that trigger; adaptive trail exit; SL=−30%.

Universe: 4,161 tokens with ≥2 converging snipers.
Block-span of sample ≈ 259 days.

## Grid (N threshold × exit config)

| N | arm | trail | Trades | Win % | $/trade | Total | $/day |
|---|---|---|---|---|---|---|---|
| 4 | +20% | 10% | 2,220 | 18.2% | $-0.38 | $-845 | $-3.26 |
| 4 | +40% | 15% | 2,220 | 16.4% | $-0.44 | $-972 | $-3.75 |
| 4 | +50% | 20% | 2,220 | 15.8% | $-0.48 | $-1,057 | $-4.08 |
| 3 | +20% | 10% | 2,723 | 19.6% | $-0.64 | $-1,741 | $-6.72 |
| 3 | +50% | 20% | 2,723 | 16.7% | $-0.66 | $-1,803 | $-6.96 |
| 3 | +40% | 15% | 2,723 | 17.5% | $-0.67 | $-1,829 | $-7.06 |
| 2 | +20% | 10% | 4,138 | 23.0% | $-0.89 | $-3,665 | $-14.15 |
| 2 | +50% | 20% | 4,138 | 18.2% | $-1.02 | $-4,240 | $-16.37 |
| 2 | +40% | 15% | 4,138 | 19.4% | $-1.02 | $-4,241 | $-16.37 |

## Best cell: N≥4, arm=+20%, trail=10%

- 2,220 trades, 18.2% win, $-0.38/trade
- Total $-845 over ≈259 days = **$-3.26/day at 0.03 BNB**
- Live realization 50-70% → $-2 to $-2/day

## vs PORTFOLIO_KOPY

PORTFOLIO_KOPY (6-KOL copy): $52/day backtest, $57/day live pace, D-dependent (~66% from D).
SNIPER_CONSENSUS: D-independent (consensus of any profitable wallets).