# D-copy backtest, this month (2026-05-29)

Window: last 29.0 days. 171 simulatable trades (skipped 49 low_mcap, 69 no_post_event).
Entry: first event after D's buy with mcap ≥ \$2,000. Sizing: 0.03 BNB.
Costs: 1% fee/side + size-aware slip + 0.00056 BNB gas.

## Strategy comparison

| Strategy | Total | $/trade | Win % | Best | Worst |
|---|---|---|---|---|---|
| **A — Mirror D's sell+1 (or timeout)** | $+281 | $+1.64 | 45.6% | $+100 | $-12 |
| **B — Adaptive trail (arm+20%/trail10%/SL-30%)** | $+398 | $+2.33 | 70.2% | $+78 | $-10 |

Daily backtest at this sizing (over ~29.0d):
- Mirror:   **$+9.69/day**
- Adaptive: **$+13.73/day**