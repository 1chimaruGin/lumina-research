# D copy-trade with mirror-D-sells (2026-05-12)

Setup:
- Copy D's BUY at +1 block; only buys ≥ $400.0
- Position: 0.03 BNB · 1% fee/side · size-aware slip
- Gas: $0.36 per tx (entry + each sell)
- Mirror D's sell ratio at +1 or +2 blocks after each D sell
- Timeout: 1000 blocks (~7.5min) — force-exit remainder at last mcap

Sample: **3,766 trades** over **162 days** (block 63,990,700 → 95,183,766)

## Headline

| Sell delay | Total | $/trade | Win % | $/day |
|---|---|---|---|---|
| **+1 block** | $+4,275 | $+1.14 | 34.9% | **$+26.39** |
| **+2 block** | $+3,602 | $+0.96 | 34.2% | **$+22.23** |

## By entry mcap bucket (+1 block sell delay)

| Bucket | Trades | $/trade @d1 | $/trade @d2 | Win % @d1 | Total @d1 | $/day @d1 |
|---|---|---|---|---|---|---|
| <5k | 2 | **$+2.56** | $+3.00 | 100.0% | $+5 | **$+0.03** |
| 5k-10k | 1,146 | **$+0.14** | $-0.03 | 29.8% | $+165 | **$+1.02** |
| 10k-20k | 952 | **$+1.68** | $+1.43 | 33.9% | $+1,604 | **$+9.90** |
| 20k-50k | 709 | **$+1.71** | $+1.57 | 40.6% | $+1,215 | **$+7.50** |
| 50k+ | 957 | **$+1.34** | $+1.21 | 37.5% | $+1,286 | **$+7.94** |

## By exit reason (+1 block sell delay)

| Reason | Trades | $/trade | Total |
|---|---|---|---|
| timeout_partial | 604 | $+12.82 | $+7,745 |
| timeout_no_d_sell | 568 | $+11.67 | $+6,630 |
| full_d_exit | 2,594 | $-3.89 | $-10,100 |

## How often D sells (after our entry)

- 0 sells from D: **568** (15.1%) — timeout exits
- 1 sell: 1,604 (42.6%)
- 2+ sells: 1,594 (42.3%)

## Top 10 winners (+1 block sell delay)

| token | name | D buy $ | entry mcap | n sells | PnL |
|---|---|---|---|---|---|
| `0x6b53244baaf5…` | Board of Peace | $555461 | $4,781,108 | 0 | **$+127.76** |
| `0x4444ebe444d0…` | BSC必生财 | $630 | $17,730 | 1 | **$+125.11** |
| `0x712fb754e1c3…` | 微博龙虾 | $941 | $8,110 | 0 | **$+108.28** |
| `0x444488e0eeab…` | 自由人生 | $946 | $22,875 | 0 | **$+108.19** |
| `0x1503046d8113…` | Board of Shitter | $332526 | $5,259,691 | 0 | **$+107.58** |
| `0x4444f59080b5…` | 蜂蜜 | $630 | $23,008 | 0 | **$+103.02** |
| `0x5cac8a9141de…` |  | $408 | $5,693 | 1 | **$+100.40** |
| `0x09212d2fd7c7…` | 微博首个AI才能发帖的超话 | $433 | $7,048 | 1 | **$+96.88** |
| `0x444490da190f…` | 自由人生 | $946 | $25,440 | 0 | **$+95.59** |
| `0x0f0535932720…` | UuU | $352227 | $6,140,038 | 0 | **$+94.57** |

## Bottom 10 losers (+1 block sell delay)

| token | name | D buy $ | entry mcap | n sells | PnL |
|---|---|---|---|---|---|
| `0x33ecec3b8e91…` | 沈腾马丽 | $1882 | $25,357 | 2 | $-15.21 |
| `0x33ecec3b8e91…` | 沈腾马丽 | $1882 | $25,357 | 2 | $-15.21 |
| `0x074b0605b04b…` |  | $630 | $16,669 | 1 | $-15.50 |
| `0x6f23a819554f…` | BINANCIAN | $279543 | $11,744,896 | 1 | $-15.80 |
| `0xdc20d8485582…` | 加密地球 Online | $1882 | $21,968 | 2 | $-15.91 |
| `0xdc20d8485582…` | 加密地球 Online | $1882 | $21,968 | 2 | $-15.91 |
| `0x4e389e4efb1f…` |  | $275860 | $27,124,256 | 1 | $-16.01 |
| `0x4444e824440d…` | ONWARDS | $1261 | $81,296 | 1 | $-16.24 |
| `0x7cd1f618a027…` | 聚焦于自己，没人相信蜉蝣也可撼树 | $1568 | $22,779 | 1 | $-16.42 |
| `0x89f4ba94a92a…` | 大表锅 | $1568 | $37,924 | 1 | $-16.43 |
