# SMART_SCORE re-grid (enriched signals) — 2026-05-15

Universe: ALPHA/SOLID/PROVEN dev tokens (Track 4), buyers_b3≥2.
Sample: 7,515 simulated, 137 skipped.

Signals (max score ≈ 3+3+2+2+2+2 + tierW(1-3) = 17):
- A smart_sniper(2527) in b0-1  HIGH 3
- B no whale >30%               MED 2
- C velocity b1→b2 ≥1.5×        HIGH 3
- D ≥0.3 BNB in 2 blk           MED 2
- E zero sells b2               MED 2
- G theme∈China/Asian/Free/BNB  MED 2
- F dev tier weight             ALPHA=3 SOLID=2 PROVEN=1
- H HARD GATE: drop MAGA/animal/listing/spam names

Exit: adaptive arm=+20% trail=10% SL=−30% max=200blk

**Overall: 7,515 trades, 15.1% win, $-2.04/trade, $-15,302 total**

## Per-score bucket

| Score | Trades | Win % | $/trade | Total | trail | sl | end |
|---|---|---|---|---|---|---|---|
| 3 | 400 | 15.5% | $-1.11 | $-446 | 52 | 27 | 321 |
| 4 | 1 | 100.0% | $+3.09 | $+3 | 0 | 0 | 1 |
| 5 | 5,376 | 13.1% | $-2.33 | $-12,500 | 708 | 521 | 4147 |
| 6 | 34 | 11.8% | $-3.47 | $-118 | 4 | 11 | 19 |
| 7 | 1,407 | 18.7% | $-1.61 | $-2,264 | 267 | 122 | 1018 |
| 8 | 119 | 21.0% | $-0.98 | $-117 | 26 | 18 | 75 |
| 9 | 123 | 42.3% | $-0.05 | $-6 | 43 | 8 | 72 |
| 10 | 43 | 39.5% | $+2.93 | $+126 | 15 | 6 | 22 |
| 11 | 8 | 50.0% | $-0.69 | $-6 | 4 | 2 | 2 |
| 12 | 2 | 50.0% | $+2.91 | $+6 | 2 | 0 | 0 |
| 14 | 2 | 100.0% | $+9.49 | $+19 | 2 | 0 | 0 |

## Cumulative threshold (score ≥ X)

| Score ≥ | Trades | Win % | $/trade | Total | $/day* |
|---|---|---|---|---|---|
| ≥3 | 7,515 | 15.1% | $-2.04 | $-15,302 | $-510.06 |
| ≥4 | 7,115 | 15.1% | $-2.09 | $-14,856 | $-495.20 |
| ≥5 | 7,114 | 15.1% | $-2.09 | $-14,859 | $-495.31 |
| ≥6 | 1,738 | 21.2% | $-1.36 | $-2,359 | $-78.64 |
| ≥7 | 1,704 | 21.4% | $-1.32 | $-2,241 | $-74.70 |
| ≥8 | 297 | 34.0% | $+0.08 | $+23 | $+0.75 |
| ≥9 | 178 | 42.7% | $+0.78 | $+139 | $+4.64 |
| ≥10 | 55 | 43.6% | $+2.64 | $+145 | $+4.84 |
| ≥11 | 12 | 58.3% | $+1.61 | $+19 | $+0.64 |
| ≥12 | 4 | 75.0% | $+6.20 | $+25 | $+0.83 |
| ≥14 | 2 | 100.0% | $+9.49 | $+19 | $+0.63 |

*$/day assumes ~30-day span for the 25k most-recent tokens — rough.

## vs original scorer

Original (132-KOL Signal A, binary magnet): 41% win at score≥10, ~breakeven.
This run uses 2,527 smart snipers + dev-tier weight + theme gate.