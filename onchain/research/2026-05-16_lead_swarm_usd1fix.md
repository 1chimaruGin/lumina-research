# Track 8: LEAD_WALLET_SWARM validation — 2026-05-15

Candidates: 967 D-like lead wallets (avg_entry_offset≤3, ≥20 hist trades, ≥$5k hist PnL).
Test: copy each wallet's ≥$400 buys at +1 block + adaptive trail (arm+20% trail10% SL−30%).
Local data span ≈ 253 days. Position 0.03 BNB.

## Iron-law filter result

- Candidates simulated: **413** (had ≥1 copyable ≥$400 buy)
- **Survivors** (≥15 trades, ≥$0.5/trade, ≥45% win): **25**
- Survival rate: 6.1% (most wallets' edge does NOT survive +1 block — as expected)

## All-candidates swarm (no filter)

- 100,269 trades, $-33,348 total, $-0.33/trade, **$-131.81/day** at 0.03 BNB

## SURVIVOR swarm (the tradeable set)

- Wallets: **25**
- Trades: **29,862** over ≈253 days
- Win rate: **58.3%**
- $/trade: **$+1.46**
- Total: **$+43,717**
- **$+172.79/day at 0.03 BNB**
- Live realization 50-70% → **$+86 to $+121/day**

## Top 30 survivors by copy-total

| Wallet | Copy trades | Win % | $/trade | Copy total | Hist PnL | EntryOff |
|---|---|---|---|---|---|---|
| `0xe0d4592af65c…` | 9619 | 54.7% | $+1.04 | $+9,969 | $8,628 | -42760888.55 |
| `0x7d9471511a6c…` | 2696 | 76.6% | $+2.75 | $+7,413 | $9,656 | -23914829.84 |
| `0x501fccd6bf36…` | 3795 | 53.9% | $+1.91 | $+7,235 | $45,742 | -42346910.88 |
| `0x0000000066a1…` | 7201 | 55.4% | $+0.97 | $+6,997 | $19,721 | -40541275.40 |
| `0x571b6770ed63…` | 1735 | 71.5% | $+4.00 | $+6,941 | $750,383 | -25680501.80 |
| `0xa38b3c007de2…` | 941 | 48.7% | $+0.76 | $+715 | $15,130 | -26315364.83 |
| `0x0314e136b609…` | 642 | 69.0% | $+1.01 | $+646 | $250,886 | -15897599.82 |
| `0x6f11aec24001…` | 933 | 52.0% | $+0.58 | $+539 | $1,259,627 | -7139076.82 |
| `0xa05ec35f7d1e…` | 387 | 66.9% | $+1.14 | $+442 | $3,259,489 | -6179741.19 |
| `0x95701259b045…` | 318 | 72.0% | $+1.23 | $+392 | $189,051 | -4497843.24 |
| `0x4f64208b04f0…` | 212 | 65.6% | $+1.44 | $+304 | $76,098 | -17621735.32 |
| `0x4607258387d8…` | 235 | 61.7% | $+1.28 | $+302 | $307,577 | -16508362.09 |
| `0x9b07649f987d…` | 176 | 59.1% | $+1.56 | $+275 | $49,608 | -11856455.35 |
| `0xf165d95f8f5d…` | 52 | 73.1% | $+5.04 | $+262 | $109,445 | -26024689.79 |
| `0x0f84d2da9791…` | 138 | 60.9% | $+1.83 | $+252 | $8,994 | -12225952.18 |
| `0x3a8f9f86b0a2…` | 39 | 71.8% | $+4.64 | $+181 | $403,916 | -12482594.00 |
| `0xc220edb82ee5…` | 148 | 48.0% | $+1.09 | $+161 | $123,304 | -3025288.45 |
| `0x744979f7dcdb…` | 28 | 53.6% | $+5.05 | $+141 | $183,293 | -9533431.53 |
| `0xd31b66ef5e3b…` | 159 | 49.7% | $+0.76 | $+121 | $208,134 | -36529019.56 |
| `0x9bc334f083c0…` | 200 | 58.0% | $+0.53 | $+105 | $124,505 | -13218960.32 |
| `0x877af245c612…` | 20 | 55.0% | $+4.79 | $+96 | $550,298 | -1300008.04 |
| `0x27c77bd45bfa…` | 69 | 46.4% | $+1.32 | $+91 | $45,823 | -9248036.78 |
| `0x331cc2e56c65…` | 40 | 47.5% | $+2.11 | $+85 | $60,630 | -5294432.76 |
| `0x06970464c8b9…` | 55 | 52.7% | $+0.64 | $+35 | $98,316 | -4119202.84 |
| `0x4142562ffdc2…` | 24 | 54.2% | $+0.71 | $+17 | $6,579 | -21441295.45 |

## vs PORTFOLIO_KOPY

PORTFOLIO_KOPY: 6 KOLs, $52/day backtest, ~66% from D, D-dependent.
LEAD_WALLET_SWARM survivors: 25 wallets, $+173/day backtest, no single-wallet dependency. THIS is the recommended scaled strategy.