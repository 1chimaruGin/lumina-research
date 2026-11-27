# KOL Sniper Insights
**Scope**: All KOLs A–K, entry_mcap ≤ $9,000, within 20 blocks of creation  
**Dataset**: 2,114 rows | 1,645 labeled | 300-day window (Feb–Apr 2026)

---

## TL;DR — Best KOLs to Copy at First Buy

| Rank | KOL | Labeled | Median | 2x | 5x | 10x | Verdict |
|------|-----|---------|--------|----|----|-----|---------|
| 1 | **D** | 100 (21%) | **4.00x** | **83%** | **39%** | **24%** | Best overall. Strong signal even before others join. |
| 2 | **K** | 329 | 1.57x | 37% | 9% | 3% | High volume, solid 2x rate. Mediocre solo but **best multi** (6.2x). |
| 3 | **E** | 175 | 1.32x | 27% | 7% | 3% | Mostly solo duds BUT when multi joins: 5.2x median, 53% hit 5x. |
| 4 | **C** | 27 (23%) | **3.00x** | 70% | 15% | 4% | All labeled are multi-KOL. Selective, high conviction. |
| 5 | **G** | 110 | 1.60x | 35% | 8% | 4% | Buys at block=0 (65% of time). Fast but mostly solo. |
| — | B | 709 | 1.25x | 24% | 6% | 2% | Noisy. 84% solo duds. Only useful as confirmation of D/K/E. |
| — | A, I, H, J | <145 | ~1.5x | ~25% | ~5% | ~2% | Too small or weak to trade solo. |

---

## KOL D — The Primary Signal

**481 total | 100 labeled | median 4.0x | 83% hit 2x | 39% hit 5x | 24% hit 10x**

- **96% of labeled D entries had another KOL join later** → D's snipes attract the crowd
- Even before confirmation, copying D at first buy has the highest baseline win rate
- D enters median **block 6** after creation (~2.7s) — fast but not fastest
- No losses below 0.8x in labeled set
- D's co-buyers in order: **B (49×), E (19×), K (14×), C (14×), A (11×)**

**Solo D (n=4)**: median 12.9x, 75% hit 5x — tiny sample but extraordinary. D's solo picks may be the sharpest calls.

| D Subset | n | Median | 2x | 5x | 10x |
|----------|---|--------|----|----|-----|
| All labeled | 100 | 4.00x | 83% | 39% | 24% |
| Solo only | 4 | 12.9x | 100% | 75% | 75% |
| Multi-KOL | 96 | 3.90x | 82% | 38% | 22% |

**Caveat**: Only 21% of D's 481 entries are labeled (79% too recent). The labeled ones skew older = more time to mature. Real-time performance may differ.

---

## KOL K — High Volume, Best Multi Upside

**329 total | 329 labeled | median 1.57x | 37% hit 2x | 9% hit 5x | 3% hit 10x**

- Mostly solo sniper (94% of trades) — solo results are mediocre (median 1.51x)
- But when K snipes and another KOL joins: **median 6.2x, 57% hit 5x, 24% hit 10x** — best multi outcome of all KOLs
- K buys at **block 9** median, same-block 16% of time
- Buys into lower entry mcap (median $5.3k) vs D ($6.8k)
- Strategy: watch K's snipes, enter only when a second KOL confirms within 20 blocks

| K Subset | n | Median | 2x | 5x | 10x |
|----------|---|--------|----|----|-----|
| Solo | 308 | 1.51x | 32% | 6% | 2% |
| Multi | 21 | **6.20x** | 100% | **57%** | **24%** |

---

## KOL E — Selective, Explosive When Multi

**175 total | 175 labeled | median 1.32x overall**

- 91% solo — those are near-useless (median 1.26x, 2% hit 5x)
- When another KOL joins (9% of cases): **median 5.2x, 100% hit 2x, 53% hit 5x, 33% hit 10x**
- E is fast: **median block 4** after creation (9% same block)
- E's signal is weak alone. E as *confirmation* of D = very high conviction

---

## KOL G — Fastest Buyer, Weakest Alpha

**110 total | 110 labeled | median 1.60x**

- **65% of buys are in the same block as token creation** — mechanically the fastest
- But alpha is poor: median 1.60x, 8% hit 5x — speed without edge
- Almost never triggers multi-KOL (only 4% rate)
- G is likely bot-driven without fundamental token selection
- Do **not** use G as a primary signal

---

## KOL C — High Hit Rate, All Multi

**115 total | 27 labeled (23%) | median 3.00x**

- Every labeled C entry was a multi-KOL token — C only buys where others already are, or is confirmed by others
- Strong stats (70% hit 2x, 15% hit 5x) but extremely low label rate (23%) means most buys are too recent to evaluate
- Similar selectivity to D, smaller volume

---

## KOL B — Volume Noise

**709 total | 709 labeled | median 1.25x**

- Most active KOL by volume, worst solo performance (median 1.18x, 2% hit 5x)
- B is the most common co-buyer with D (49 overlap tokens) — B confirms D's picks frequently
- **Use B only as confirmation**, never as primary signal
- B solo = skip

---

## The Core Problem: You Cannot Predict Multi-KOL at Entry

| At first buy, you see... | Probability another KOL joins within 20 blocks |
|--------------------------|-----------------------------------------------|
| Any KOL snipe | **2%** |
| D snipes first | 2% |
| E snipes first | 2% |
| Speed / entry mcap / any feature | No correlation |

The `multi_kol=1` flag (where results are good) reflects joins that happen **anywhere from same block to hours later**:
- Same block: 2%
- Within 20 blocks (sniper window): 33%
- Within ~90s (200 blocks): 76%
- Rest: over many blocks/hours

**You cannot know at entry whether a second KOL will join.**

---

## What To Do

### Option 1: Copy D blindly at every snipe
- Entry: D's entry mcap (~$6.8k median)
- Expected: median 4x, 83% hit 2x, 39% hit 5x
- Risk: 79% of D's entries have no label yet — unknown forward performance
- **Best blind-copy KOL**

### Option 2: Copy D, wait for B/E/K to confirm, enter fast
- Problem: by the time 2nd KOL buys, price already moved median **1.65x** (p75 = 2.63x higher)
- Adjusted performance at 2nd KOL's price: median 2.14x, 57% hit 2x, **11% hit 5x**
- Only viable if you can detect the 2nd KOL's **pending tx** (mempool) and bundle into same block

### Option 3: Monitor G/E/I for same-block buys as canary
- G buys at block=0 on 65% of its tokens — use as very early signal
- Then watch for D/K/E to join within next 10 blocks
- If D joins within 10 blocks of G: very high conviction window

### Priority KOL Watch Order
```
D  →  primary signal (best solo + best multi)
K  →  secondary (high volume, explosive multi)
E  →  tertiary (fast entry, great when confirmed)
C  →  selective confirmation
B  →  noise filter only (when B + D overlap = stronger)
G  →  speed indicator only, not alpha
```

---

*Generated 2026-04-07 | kol-dataset/scripts/sniper_all_kols.py + sniper_peak_labels.py*
