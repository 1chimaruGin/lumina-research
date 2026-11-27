# Deep behavioral analysis — KOL A, D, I (and C for comparison)
*Based on 6,461 Transfer events / 30 days / 4 wallets / 2,067 (KOL,token) pairs*

## Executive summary

**These are three completely different traders.** They are NOT a single playbook —
they are three independent professional patterns. If you want to "be like them," pick
ONE archetype and learn it deeply, don't try to be all three.

| KOL | Archetype | Tokens/30d | Hold (median) | Buy/sell ratio | What they're good at |
|---|---|---|---|---|---|
| **A** | High-volume opportunist + re-entry sniper | 1,105 (37/day) | 4.9 hours | 1.30 | Scale; pyramid into winners |
| **D** | Selective early-buyer | 127 (4.2/day) | 11 minutes | 0.93 | Picks winners early, exits cleanly |
| **I** | Disciplined ladder-exit professional | 47 (1.6/day) | 3.2 minutes | 0.54 | Risk control; 3-step scale-out |
| C | (broad scalper) | 788 (26/day) | 9.9 hours | 0.99 | mid-volume, balanced in/out |

If your goal is "professional consistency," **KOL I is the cleanest archetype to imitate.**

---

## KOL A — the high-volume opportunist

```
Tokens (30d):           1,105     (~37 unique tokens/day)
Total events:           3,791
Buys:                   2,141
Sells:                  1,650
Buy/sell ratio:         1.30      (more buys than sells — pyramid bias)
Tokens completed:       646
Tokens still holding:   458       (41% of positions still open)
Hold time:    p25=4.8m  p50=4.9h  p75=70h   p90=129h   max=15 days
Token age at entry:     p25=13m   p50=112m  (~2hr)    p75=24h
Re-entry:               avg 1.94 buys/token, MAX 23 BUYS in single token
```

### Style: opportunist with conviction-scaling

A is the most active. Their hallmarks:
- **Scales in aggressively on conviction.** 23 separate buys in a single token means
  they're pyramiding — adding more as price moves their way.
- **Holds long when right.** p90 hold = 129 hours (5 days). They don't flip everything,
  they ride the few that work.
- **Holds short on noise.** p25 = 4.8 minutes. Quick exit on dead tokens.
- **Wide net.** 37 tokens/day means most are tiny tests.

### Themes A trades
`pepe, america, trump, coin, ethereum, dog, elon, first, fight, spacex, mars, asteroid`

Political/cultural memes + classic dog/frog. Volume-driven retail-narrative trader.

### Why it's hard to imitate A
You need: (1) capital to scale, (2) infrastructure to monitor 1,000+ positions, (3) the
discipline to NOT scale into losers (which we can't see from data). Their "23-buy" tokens
are likely either (a) a winner they pyramided OR (b) a bag they kept doubling down on
hoping it recovers. We can't tell without P&L data.

---

## KOL D — the selective early-buyer

```
Tokens (30d):           127       (~4.2 unique tokens/day)
Total events:           291
Buys:                   140
Sells:                  151
Buy/sell ratio:         0.93      (close to balanced)
Tokens completed:       81
Tokens still holding:   46
Hold time:    p25=4m    p50=11m   p75=6h    p90=69h    max=8 days
Token age at entry:     p25=2m!!  p50=96m   p75=17h
Re-entry:               avg 1.10 buys/token (rarely re-enters)
```

### Style: pick early, hold short, no pyramiding

D is the OPPOSITE of A:
- **Enters extremely early.** p25 token age at entry = 2 MINUTES after launch. That's
  fastest of all four KOLs. D is on the absolute leading edge.
- **Doesn't re-buy.** 1.10 average buys/token = "one shot, hold or fold."
- **Median hold 11 minutes.** Either it pumps fast or D is out.
- **Very selective.** 4.2 tokens/day vs A's 37.

### Themes D trades
`national, immigration, customs, scam, altman, pepe, michael, chloe, rocket, frog,
aliens, are, man`

Topical, current-event-driven. "Saint Michael," "NICE," "Scam Altman," "Aliens."
D picks themes before they become consensus.

### Imitating D
**This style is achievable but requires fast detection.** The challenge: detecting
fresh launches within 2 minutes (~10 ETH blocks). With WSS + a cheap RPC this is
realistic. The harder question is HOW D picks WHICH 4 tokens out of the ~5,000 launched
that day — that's where domain knowledge / theme-recognition matters.

---

## KOL I — the disciplined ladder-exit professional

```
Tokens (30d):           47        (~1.6 unique tokens/day)
Total events:           219
Buys:                   77
Sells:                  142       (~2× more sells than buys!)
Buy/sell ratio:         0.54      ← SCALES OUT systematically
Tokens completed:       45
Tokens still holding:   2         (96% of positions cleanly closed)
Hold time:    p25=48s!  p50=3.2m  p75=24m   p90=84m    max=50 hours
Token age at entry:     p25=3.4m  p50=12m   p75=91m
Re-entry:               avg 1.64 buys, 3.02 SELLS/token
                        (single buy, multi-leg exit — classic ladder)
```

### Style: surgical sniper with mechanical exit ladder

I is the most professional pattern in the dataset:
- **Almost never holds.** Only 2 of 47 tokens still open after 30 days. Disciplined.
- **Multi-leg exits.** ~3 sell events per buy event. This is a 3-step ladder:
  sell 1/3 at +X%, 1/3 at +Y%, 1/3 at +Z% (or stop). Risk control built in.
- **Fastest p25 hold (48 seconds).** When they're wrong, they're out IMMEDIATELY.
- **Most selective.** 1.6 tokens/day. Quality over quantity.

### Themes I trades
`trump, national, immigration, customs, asteroid, scam, altman, effect, cloudcash,
justice, sabatino, shiba`

Overlaps heavily with D's themes — both pick the same narratives, just at different times.

### **THIS is the pattern most worth imitating**
For a paper trader / RL agent target:
- **Action space:** buy_size ∈ {0, 0.01, 0.03, 0.06 ETH} — single buy
- **Exit policy:** scale out in 3 steps (e.g. 33% at +30%, 33% at +100%, 33% at +200% or trail-stop)
- **Position discipline:** hard SL, hard timeout (~90 minutes max)
- **Selectivity:** target 1–3 trades/day, not 30
- **Win/loss:** symmetric — quick exit either way

This is a MUCH narrower behavior space than A's. Easier to bound, easier to score.

---

## Co-trade sequence — who enters first?

For tokens where ≥2 priority KOLs enter, we tracked the order:

```
KOL     1st-arrival    2nd    3rd
 A          39          27     5
 D          12          10     8
 I           4           4     3
 C          22          36     3
```

A is most often "first" (39 times) — but this is dominated by the broad-net effect:
they're in everything, so they're often first by accident. **D is interesting** — enters
first 12 times despite only 127 tokens total, which is a HIGH first-arrival rate.
**I is most often a follower** but very deliberate.

### Median time gap between consecutive entries

| Path | n | median secs | implication |
|---|---|---|---|
| **D → C** | 9 | **84s** | When D enters, C usually follows within ~1.5 min |
| I → A | 5 | 276s | When I enters, A follows in ~4.5 min |
| A → D | 10 | 7,584s | A→D is slow (~2hr) — D ignores most of A's picks |
| A → C | 31 | 95,520s | A→C is hours — they overlap on common picks, not follows |

**Strongest signal: D → C.** When D buys a fresh token, C follows in ~84 seconds.
That suggests **D's first-buy is the leading indicator** — C is C the follower of D.

### What this means for our strategy
- **Watch D first.** A new D entry on a fresh token (≤10 min old) is a strong signal.
- **A's signals are noisier** because A enters everything.
- **I's signals are LATE** — by the time I buys, the trade may already be developing.

---

## Token overlap matrix

How much does each KOL's basket overlap with another's?

```
                A      D      I      C       (% of K1's tokens that are in K2's set)
       A     100%   4.9%   1.5%   17.2%
       D    42.5%   100%   6.3%   32.3%
       I    36.2%   17.0%  100%   19.1%
       C    24.1%   5.2%   1.1%   100%
```

Reading: 42.5% of D's tokens are also in A's basket. But only 4.9% of A's are in D's
(because A trades 8.7× more tokens). D and I are NOT clones of each other (only 17% overlap)
— they pick different specific tokens, just with similar themes.

**Implication:** these are genuinely independent traders, not a single coordinated pump
group. Their convergence on the same token (3+ KOLs in 30d) is a real cross-validation
signal — they each independently picked it.

---

## Re-entry pattern

```
         avg_buys/tok    avg_sells/tok    max_buys_in_one
 KOL A        1.94            1.49             23
 KOL D        1.10            1.19              3
 KOL I        1.64            3.02              9
 KOL C        1.37            1.38             12
```

- **A pyramids hard** (max 23 buys in one token).
- **D rarely re-enters** (1.10 ≈ "one and done").
- **I scales out** (3 sells per 1.64 buys = consistent ladder pattern).
- **C is balanced** (similar in/out per token).

---

## Recommendations for "be like them"

### If you want to learn ONE style → **imitate KOL I**

Reasons:
1. Smallest action space (1.6 trades/day, single-buy/multi-sell)
2. Most discipline (96% closed positions)
3. Cleanest exit logic (3-step ladder)
4. Themes overlap with D — same narrative-recognition skill is useful
5. Doesn't require infrastructure to monitor 1,000s of tokens

### Concrete RL-agent target spec (KOL I clone)

```
state:
  - token_age_minutes        (KOL I p25 = 3.4 min — fresh)
  - n_curated_kols_in_first_10_blocks
  - whether D entered first (positive prior)
  - mcap_at_observation
  - block_velocity (events/min so far)

action:
  - PASS
  - BUY 0.01 ETH (small probe)
  - BUY 0.03 ETH (full conviction)

exit_policy (mechanical, not learned initially):
  - sell 33% at first peak ≥ +30% from entry
  - sell 33% at +100%
  - sell 33% at +200% or trail-stop
  - hard timeout 90 minutes
  - hard SL -50%

reward:
  - net_pnl_after_gas (simple) — we need price-history data first

target:
  - 1-3 trades/day
  - >50% winners (KOL I has 96% completed cycles, suggesting high discipline)
```

### What we DON'T have yet (to actually train)

- Per-trade P&L (need to back out price from swap event pairs)
- Token-features at observation time (mcap, holder count, liquidity)
- Time-of-day pattern (block timestamps not converted yet)

These are the next data-collection steps if you want to build the RL agent.

---

## Files

- `data/kol_trade_timeline.jsonl` — every event with token metadata + launch-relative timing
- `data/kol_style_analysis.txt` — raw script output
- `data/PHASE_2_FINDINGS.md` — Phase 2 summary
- This file — behavioral analysis
