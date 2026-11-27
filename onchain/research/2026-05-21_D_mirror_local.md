# Track 10b: D-only mirror exit (local CH, last 30d) — 2026-05-21

Strategy: +1 block entry after D's BUY ≥$400 (quote-aware), 
+1 block exit after D's SELL (or timeout at 1000 blocks).

Local DB span (~14d stale of today). Block-span of trades ≈ 29 days.
Sample: **672 simulatable copy trades**.

## Exit-reason breakdown

| Reason | Trades |
|---|---|
| mirror_sell+1 | 631 |
| timeout_last_mcap | 41 |

## Results

| Sizing | Total PnL | $/trade | Win % | $/day backtest |
|---|---|---|---|---|
| **fixed 0.03 BNB** | $+296.45 | $+0.44 | 41.4% | **$+10.22** |
| **5% prop (cap 0.3 BNB)** | $+599.64 | $+0.89 | 41.8% | **$+20.68** |

## vs PORTFOLIO_KOPY's D-only (adaptive trail, 30d)

PORTFOLIO_KOPY D (adaptive trail arm=+15% trail=10% SL=-30%): 117 trades, 
54.7% win, $+0.09/trade, $+10 total → ~$0.33/day (noise).
This run: mirror-M-sell exit (no adaptive logic).