# D-copy entry-delay sweep (2026-05-31)

Window: last 29.0 days. 408 D buys this month.
Per-delay: enter at first event with `blk ≥ D_buy + delay` AND `mcap ≥ \$2k`.
Sizing: 0.03 BNB. Costs: 1% fee/side + slip + gas.

## Results grid

| Entry delay | trades | skip_low | mirror $/tr | mirror win% | mirror $/day | **adaptive $/tr** | **adaptive win%** | **adaptive $/day** |
|---|---|---|---|---|---|---|---|---|
| **+1** | 347 | 26 | $+2.40 | 49.9% | $+28.77 | **$+1.84** | **71.2%** | **$+21.97** |
| **+2** | 346 | 26 | $+0.30 | 41.3% | $+3.57 | **$+0.28** | **57.8%** | **$+3.40** |
| **+3** | 343 | 26 | $+0.63 | 43.7% | $+7.41 | **$+0.87** | **62.4%** | **$+10.34** |
| **+5** | 338 | 26 | $+0.17 | 43.8% | $+2.04 | **$+0.87** | **62.4%** | **$+10.11** |
| **+10** | 335 | 26 | $-1.64 | 34.0% | $-18.90 | **$-0.36** | **56.1%** | **$-4.21** |

## How latency hurts
- Adaptive: +1blk → $+21.97/day,  +3blk → $+10.34/day  (-52.9% delta)
- Mirror:   +1blk → $+28.77/day,  +3blk → $+7.41/day  (-74.3% delta)