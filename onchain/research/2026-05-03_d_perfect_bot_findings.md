# KOL D — full trading playbook (2026-05-03)

D's wallet: `0x2ce9d43d1cba6ae31d7f07bfe0098dfa2d833373`

Sample window: 4,203 unique D-tokens (3,900 fully realized, 303 positions still open)

## 1. Headline P&L (REALIZED only)
- **Total realized P&L: $+72,388,449** (3,900 round-trips)
- **Win rate: 69.8%** (2,721W / 1,179L)
- **Per-trade avg: $+18,561.14**
- Concentration: top 5% = $+67,458,423 (93%);  top 10% = $+80,686,504 (111%);  top 20% = $+81,312,670 (112%)
- Bottom 20% drag: $-9,209,640
- Open (unrealized) BNB at risk: 36,271.0 BNB (~$23,213,438)

## 2. Position sizing (BNB on first buy)
- p10=0.5881  p25=0.6371  **p50=0.676 BNB ($433)**  p75=1.478  p90=432.241
- Mean: 71.888 BNB ($46008)
- p10/p90 spread: 735× — highly variable

## 3. Entry timing (blocks after token creation)
- p25=3  **p50=7 blocks (~3.1s)**  p75=34  p90=1216
- Within 5 blocks: 47.5%
- Within 10 blocks: 56.6%
- Within 30 blocks: 73.6%

## 4. Hold time
- p25=40  **p50=102 blocks (~46.1s)**  p75=389  p90=31887

| Hold range | n | Win % | Total $ | Per-trade |
|---|---|---|---|---|
| ≤5blk | 20 | 60.0% | $-88,174 | $-4408.69 |
| 6-30blk | 713 | 61.6% | $+1,326,645 | $+1860.65 |
| 31-100blk | 1,193 | 66.9% | $+18,336,437 | $+15370.02 |
| 101-200blk | 634 | 79.7% | $+24,685,092 | $+38935.48 |
| >200blk | 1,340 | 72.2% | $+28,128,448 | $+20991.38 |

## 5. Exit-multiplier distribution
- exit < 0.5× entry: 0.0%
- exit < 0.7×: 0.0%
- exit < 1.0× (any loss): 0.0%
- exit ≥ 1.5×: 0.0%
- exit ≥ 2.0×: 0.0%
- exit ≥ 5.0×: 0.0%

## 6. KOLs that bought BEFORE D (clean-KOL set, 132)
```
  0 prior KOLs: 3,736 tokens (95.8%)
  1 prior KOLs:    78 tokens (2.0%)
  2 prior KOLs:    51 tokens (1.3%)
  3 prior KOLs:    13 tokens (0.3%)
  4 prior KOLs:     8 tokens (0.2%)
  5 prior KOLs:     6 tokens (0.2%)
  6 prior KOLs:     5 tokens (0.1%)
  7 prior KOLs:     2 tokens (0.1%)
```
D leads vs follows: MOSTLY LEADS

## 7. Co-KOL pattern within ±2 blocks of D
```
  0 co-KOLs: 3,771 tokens (96.7%)
  1 co-KOLs:   105 tokens (2.7%)
  2 co-KOLs:    21 tokens (0.5%)
  3 co-KOLs:     3 tokens (0.1%)
```

## 8. Dev-tier preference
| Tier | Trades | Win % | Total P&L | Per-trade | Avg size BNB |
|---|---|---|---|---|---|
| B_proven | 631 | 73.1% | $+15,524,041 | $+24602.28 | 69.951 |
| C_active | 63 | 66.7% | $+1,782,267 | $+28289.95 | 73.438 |
| D_known | 67 | 68.7% | $+173,334 | $+2587.08 | 16.123 |
| F_unknown | 54 | 66.7% | $+138,374 | $+2562.47 | 11.227 |
| ? | 3,085 | 69.2% | $+54,770,433 | $+17753.79 | 74.525 |

## 9. Position-size signal (does D size up on winners?)
- Top 25% biggest positions: win 63.7%, avg $+73,841.95/trade
- Bottom 25% smallest positions: win 78.1%, avg $+122.02/trade
- Verdict: D KNOWS THE SIGNAL — sizes up on winners

## 10. Time-of-day (token creation, JST hour)
```
  00:00 JST  n= 47  pnl=$+460,814  ██████████████████
  01:00 JST  n= 54  pnl=$+1,258,272  ████████████████████
  02:00 JST  n= 15  pnl=$ +11,563  █████
  03:00 JST  n=  7  pnl=$    +100  ██
  04:00 JST  n=  9  pnl=$ +63,668  ███
  05:00 JST  n=  2  pnl=$ -22,505  
  06:00 JST  n=  5  pnl=$+182,532  █
  07:00 JST  n=  2  pnl=$    +974  
  08:00 JST  n=  4  pnl=$+795,160  █
  09:00 JST  n=  7  pnl=$+703,103  ██
  10:00 JST  n=  7  pnl=$+241,578  ██
  11:00 JST  n= 19  pnl=$ +92,644  ███████
  12:00 JST  n= 34  pnl=$+228,956  █████████████
  13:00 JST  n= 44  pnl=$+269,554  ████████████████
  14:00 JST  n= 34  pnl=$+237,436  █████████████
  15:00 JST  n= 53  pnl=$-331,882  ████████████████████
  16:00 JST  n= 47  pnl=$+613,359  ██████████████████
  17:00 JST  n= 50  pnl=$+2,996,583  ███████████████████
  18:00 JST  n= 66  pnl=$+825,604  █████████████████████████
  19:00 JST  n= 58  pnl=$+462,523  ██████████████████████
  20:00 JST  n= 53  pnl=$+1,826,766  ████████████████████
  21:00 JST  n= 78  pnl=$+3,873,544  ██████████████████████████████
  22:00 JST  n= 43  pnl=$+648,754  ████████████████
  23:00 JST  n= 77  pnl=$+2,178,916  █████████████████████████████
```

## 11. Entry mcap distribution (USD)
- p25=$5,211  **p50=$6,776**  p75=$10,527  p90=$3,145,791
- Mean: $649,322

---
## Bot rules — 'trade like D'

Entry gate (must satisfy ALL):
  1. Token age: enter within ≤34 blocks of creation (p75 of D's window)
  2. Entry mcap: in [$5,211, $10,527] sweet spot
  3. Dev tier: bias to C_active ($+28290/trade), B_proven ($+24602/trade), ? ($+17754/trade)

Position sizing:
  - Default: 0.676 BNB. Cap at 432.241.
  - At retail constraint (0.03 BNB user max), this is 4.4% of D's typical size — expect 4.4%× of D's per-trade $ profit.

Exit policy:
  - Hard timeout: 389 blocks (~175s) — D's p75 hold time
  - SL: tight. 0% of D's exits are <0.5× — D never lets positions decay
  - TP: don't be greedy. Only 0.0% of D's exits ≥2×, only 0.0% ≥5×. Most are <1.5×.