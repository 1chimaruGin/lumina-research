# Track 10b: M-only mirror exit (local CH, last 30d) — 2026-05-21

Strategy: +1 block entry after M's BUY ≥$400 (quote-aware), 
+1 block exit after M's SELL (or timeout at 1000 blocks).

Local DB span (~14d stale of today). Block-span of trades ≈ 29 days.
Sample: **69 simulatable copy trades**.

## Exit-reason breakdown

| Reason | Trades |
|---|---|
| mirror_sell+1 | 46 |
| timeout_last_mcap | 23 |

## Results

| Sizing | Total PnL | $/trade | Win % | $/day backtest |
|---|---|---|---|---|
| **fixed 0.03 BNB** | $-160.04 | $-2.32 | 36.2% | **$-5.52** |
| **5% prop (cap 0.3 BNB)** | $-314.22 | $-4.55 | 36.2% | **$-10.84** |

## vs PORTFOLIO_KOPY's M-only (adaptive trail, 30d)

PORTFOLIO_KOPY M (adaptive trail arm=+15% trail=10% SL=-30%): 117 trades, 
54.7% win, $+0.09/trade, $+10 total → ~$0.33/day (noise).
This run: mirror-M-sell exit (no adaptive logic).