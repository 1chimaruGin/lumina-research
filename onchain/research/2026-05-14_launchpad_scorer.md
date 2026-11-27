# Launchpad scorer backtest — D-kelly adaptive exit (2026-05-14)

Universe: magnet-devs (n=375) × buyers_b3 ≥ 2; latest 20,000 tokens scored, 19,405 simulated.

Score components (max 15):
- A. Clean KOL in block 0-1            (HIGH 3)
- B. Max buyer share ≤ 30%             (MED  2)
- C. Buy velocity b1→b2 ≥ 1.5×         (HIGH 3)
- D. ≥0.3 BNB in first 2 blocks      (MED  2)
- E. Zero sells in block 2             (MED  2)
- F. Dev is magnet (pre-filter)         (HIGH 3) [always 1]

Exit: adaptive (arm=+20% trail=10% SL=−30% max=200 blocks)

## Per-score-bucket results

| Score | Trades | Win % | $/trade | Total | trail | SL | end |
|---|---|---|---|---|---|---|---|
| **3** | 4 | 0.0% | $-1.19 | $-5 | 0 | 0 | 4 |
| **5** | 2,136 | 9.7% | $-1.25 | $-2,675 | 191 | 93 | 1852 |
| **7** | 16,629 | 13.0% | $-2.07 | $-34,468 | 2219 | 869 | 13541 |
| **8** | 26 | 26.9% | $-0.83 | $-22 | 8 | 2 | 16 |
| **9** | 347 | 32.6% | $-1.15 | $-401 | 116 | 37 | 194 |
| **10** | 232 | 40.9% | $+0.25 | $+59 | 92 | 36 | 104 |
| **12** | 29 | 41.4% | $-1.09 | $-32 | 13 | 12 | 4 |
| **13** | 1 | 100.0% | $+1.50 | $+2 | 0 | 0 | 1 |
| **15** | 1 | 0.0% | $-6.49 | $-6 | 0 | 1 | 0 |

## Cumulative threshold (score ≥ X)

| Score ≥ | Trades | Win % | $/trade | Total |
|---|---|---|---|---|
| **≥ 3** | 19,405 | 13.4% | $-1.93 | $-37,548 |
| **≥ 5** | 19,401 | 13.4% | $-1.94 | $-37,543 |
| **≥ 7** | 17,265 | 13.8% | $-2.02 | $-34,868 |
| **≥ 8** | 636 | 35.8% | $-0.63 | $-400 |
| **≥ 9** | 610 | 36.2% | $-0.62 | $-378 |
| **≥ 10** | 263 | 41.1% | $+0.08 | $+22 |
| **≥ 12** | 31 | 41.9% | $-1.18 | $-37 |
| **≥ 13** | 2 | 50.0% | $-2.50 | $-5 |
| **≥ 15** | 1 | 0.0% | $-6.49 | $-6 |