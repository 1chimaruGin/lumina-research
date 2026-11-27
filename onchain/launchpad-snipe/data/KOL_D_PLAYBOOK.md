# KOL D — BSC fourmeme playbook (deep analysis)
*Wallet: `0x2ce9d43d1cba6ae31d7f07bfe0098dfa2d833373`  ·  487-day window: Dec 2024 – Apr 2026*

## Headline numbers

| Metric | Value |
|---|---|
| Tokens traded | **4,203** |
| Buys / sells | 5,061 / 6,803 (more sells = scales out) |
| Buy/sell ratio | 0.74 |
| Daily rate | 8.6 tokens/day, 24 events/day |
| **Total deployed capital (BNB-in)** | **343,723 BNB (~$220M cycled)** |
| **Net PnL (lifetime)** | **+76,836 BNB (~$49.2M)** |
| **PnL/day** | **+157.8 BNB (~$101k/day)** |
| Win rate | 64.7% |
| Avg win / avg loss | +49% / −37% (1.31 ratio) |
| Implied edge per trade | +18.5% |

D is making **~$100k/day in profit** from BSC fourmeme alone. This is a top-tier
professional. Below is the data-derived playbook.

---

## Rule 1 — **Speed kills**

Token age at first buy is the single strongest behavioral feature:

| | Winners | Losers | Bags |
|---|---|---|---|
| p50 (median) age | **9 blocks (4s)** | 17 blocks (7.6s) | 72 blocks (32s) |
| mean age | 120 blocks | 324 blocks | 477 blocks |

**The faster D enters, the higher the win rate.** Median winner entry = ~4 seconds
after launch. Median loser/bag = 8–32 seconds. By block 30, the trade is already
likely a loser.

D's overall p50 entry age = 12 blocks (5.4s). They're sniping the first 5 seconds
of nearly every fresh fourmeme launch.

---

## Rule 2 — **Migration is NOT the goal**

The tokens D bought break down by migration outcome:

| | n | win rate | net PnL |
|---|---|---|---|
| Migrated to PCS | 552 | 32% | **+124 BNB total** |
| Did NOT migrate | 3,812 | **69%** | **+69,141 BNB total** |

**99.8% of D's profit comes from tokens that NEVER migrated.** D scalps the early
pump on the bonding curve and **exits before migration**. When migration happens,
the price gaps and D can't get the same fill — D's already gone.

This is the OPPOSITE of our V3 strategy (which targets A_elite tokens that DO
migrate). Two valid but different strategies.

---

## Rule 3 — **Avoid A_elite. Hunt B_proven and C_active**

D's per-tier outcomes:

| tier | n | win% | bag% | net BNB | BNB/trade |
|---|---|---|---|---|---|
| **B_proven** | 3,380 | 64.8% | 8.0% | **+54,164** | +16.0 |
| **C_active** | 343 | **70.6%** | 0.6% | +15,258 | **+44.5** ← best |
| D_known | 317 | 65.6% | 3.2% | +732 | +2.3 |
| F_unknown | 317 | 53.0% | 15.8% | −734 | −2.3 |
| **A_elite** | **7** | 28.6% | 28.6% | **−156** | **−22.2** ← avoid |

**D essentially never trades A_elite (7 tokens out of 4,364).** When they do, they lose.

Our V3 BSC trader targets A_elite. D AVOIDS A_elite. We're playing a fundamentally
different game from D — and D is the one printing.

**The biggest hunting ground is B_proven** (devs with 1+ prior graduate). 77% of
D's trade volume. The tier hits 64.8% win rate AT D'S SPEED. C_active is even
higher quality per trade ($44.5 BNB profit avg) but lower volume.

---

## Rule 4 — **Multi-KOL convergence at b10 is a real signal**

| feature | Winners | Losers |
|---|---|---|
| Other curated KOLs by block 10 (median) | **6** | 2 |
| Other curated KOLs by block 10 (mean) | 7.0 | 4.5 |

When 6+ other KOLs land within 10 blocks of launch, D wins. When only 2, often
loses. **This validates our KOL_RUSH theory** — but D appears to be acting on it
in real time, not just observing.

---

## Rule 5 — **Holders_b30 is the win signal**

| | Winners | Losers |
|---|---|---|
| holders_b30 (median) | **24** | 15 |

By block 30 (~14s after launch), winners have ~1.6× more unique holders than
losers. This isn't a perfect predictor, but it's strong.

---

## Rule 6 — **Sell faster on losers, hold longer on winners**

| | Winners | Losers |
|---|---|---|
| Hold time p50 | **49.5 sec** | 31.5 sec |
| Hold time p75 | 162.5 sec | 187 sec |
| Hold time p90 | 3,948 sec (66min) | **132,330 sec (37 hours!)** |

Tellingly:
- **Winners**: median 49s hold, max ~1 hour. Disciplined.
- **Losers**: median 31s (cuts losers FAST) but p90 jumps to 37 HOURS — those are bagheld losses where D got stuck.

D's discipline: when down, exit in 30s. When up, ride 1-3 minutes. When stuck (rug or no liquidity), bag eats 37+ hours.

---

## Rule 7 — **Don't size up on uncertain tokens**

| | p25 BNB | p50 BNB | p75 BNB | mean BNB |
|---|---|---|---|---|
| Winners | 0.64 | **0.68** | 1.48 | 82.5 |
| Losers | 0.68 | 1.17 | 1.97 | 86.9 |
| **Bags** | 0.74 | **1.47** | 3.82 | 135.5 |

Bags average **2× larger position** than winners. D's biggest bags came from
sizing up on tokens that turned out to be rugs. **Discipline = small probes
unless the conviction is overwhelming.**

D's overall:
- p10 position: 0.59 BNB
- p50: 0.69 BNB ($442)
- p75: 1.52 BNB
- p90: 434 BNB ($278k) — these are the conviction plays
- p99: 941 BNB ($601k)
- max single position: 3,827 BNB ($2.4M)

So 90% of D's trades are 0.6–1.5 BNB ($380–$960). The "big" plays are the
conviction outliers, not the default.

---

## Rule 8 — **Per-trade return distribution**

```
p5  : −100%   (full rug, 1 in 20)
p10 : −47%
p25 : −10%
p50 : +13%   (median trade earns +13%)
p75 : +44%
p90 : +88%
p95 : +126%
```

**Median trade earns +13%. Top quartile earns +44%+.** The distribution is
right-skewed: lots of small wins, occasional 100%+ wins, with a 5% tail of full
rugs.

**Avg win +49% / avg loss −37% × 64.7% win rate = +18.5% expected per trade.**
At p50 position size 0.68 BNB, that's +0.126 BNB ($81) per trade × 8.6 trades/day
= **~$697/day expected** at D's median position size.

---

## Decision-tree summary (the playbook in one diagram)

```
NEW TOKEN DETECTED on fourmeme PROXY_MANAGER
│
├─ Token age > 30 blocks?  ─── PASS (too late, win rate drops)
│
├─ Dev tier == A_elite?    ─── PASS (D avoids; lose by stat)
├─ Dev tier == F_unknown?  ─── PROCEED with smaller position (15% bag rate)
├─ Dev tier ∈ {B_proven, C_active, D_known}?  ─── PROCEED
│
├─ Wait 10 blocks for KOL count + buyer count snapshot
│   ├─ ≥6 curated KOLs in first 10 blocks  ─── HIGH conviction
│   ├─ ≥4 KOLs by b10 + holders_b30 ≥ 20   ─── MEDIUM conviction
│   ├─ ≤2 KOLs and holders_b30 < 15        ─── PASS or tiny probe
│
├─ Position sizing:
│   ├─ HIGH conviction:    size up (D's p75 = 1.5 BNB, p90 = 434 BNB)
│   ├─ MEDIUM:             default 0.7 BNB (D's p50)
│   ├─ LOW conviction:     0.5–0.6 BNB probe
│
├─ Exit rules:
│   ├─ If price moves UP within 30s    →  hold 50–162s, scale out
│   ├─ If price flat/down at 30s        →  EXIT immediately
│   ├─ If TP hit (+50%)                  →  scale out 50%
│   ├─ Hard SL (−50% from entry)        →  full exit
│
└─ NEVER let a losing position become a "bag" — better to cut at −20%
   than hold 37 hours hoping for recovery.
```

---

## How this differs from our V3 BSC strategy

| | Our V3 | KOL D |
|---|---|---|
| Target tier | A_elite | B_proven + C_active |
| Entry block | 10 | 5–10 |
| Hold | 1000 blocks (~7.5min) | ~50–200s typically |
| TP | 5× | scales out, no fixed cap |
| SL | 30% | tighter — exits when momentum fails |
| Size | 0.03 BNB | 0.6–1.5 BNB typical |
| Trade count | 17.8/day backtest | 8.6/day actual |
| Daily PnL | $187 backtest | $101k actual |

**We're trading a totally different pool.** D's pool (B_proven) has 600,000+
tokens. Ours has 1,458 (A_elite). D's hunting ground is 400× larger but each
token has less expected value — D wins by **speed and turnover**.

---

## RL agent target: "be like D" at 0.03 BNB scale

D's median position is 0.68 BNB. At our 0.03 BNB cap, we're 22× smaller.
Slippage on bonding curve is roughly proportional to size, so at 0.03 BNB our
slip is ~4% of D's per-trade slip — actually BETTER fills than D gets.

**Expected return at 0.03 BNB scaled position:**
- D's edge: +18.5% per trade
- 8.6 trades/day × 0.03 BNB × 0.185 = **+0.048 BNB/day = ~$30/day**

That's the floor. With improvements:
- Better selectivity (only trade ≥6 KOL signals, where D wins ~70%) → +30%
- Multi-trade per token (D's re-entries) → +20%
- Avoid A_elite blind spot (we currently only trade A_elite!) → 10× pool

A "be-like-D" agent at 0.03 BNB targeting B_proven/C_active could realistically aim for
**$80–120/day**. About what V3 already gets but on a completely different pool.

### State features for the agent

```python
state = {
  "token_age_blocks":   int,      # entry < 10 blocks ideal
  "dev_tier":           {A_elite, B_proven, C_active, D_known, F_unknown},
  "n_curated_kols_b10": int,      # 0..N (D wins at ≥6)
  "n_buyers_b3":        int,      # 0..N
  "holders_b30_proxy":  int,      # may not be observable at b10 — use b10 holders
  "first_buy_mcap":     float,    # USD
  "bnb_in_so_far":      float,    # cumulative bonding-curve BNB raised
}
```

### Action space

```python
action = {
  PASS:        do nothing
  PROBE:       buy 0.015 BNB
  STANDARD:    buy 0.030 BNB (max per user constraint)
}
```

### Exit policy (mechanical, like KOL I on ETH)

```python
exit_rules:
  - 33% sell at first peak ≥ +30%
  - 33% sell at +60%
  - 34% sell at +120% or trail-stop
  - hard SL at −20% (TIGHT — D never lets a token become a bag)
  - hard timeout 200 blocks (~90 sec)
```

### Reward signal (for training)

```python
reward = pnl_bnb_realized × BNB_USD - gas_cost_USD
```

We have all the labeled data for this from the existing event tables.

---

## What's missing before we can train

1. ✅ Per-token D entry events — DONE (in `kol_d_bsc_profile.csv`)
2. ✅ Per-token outcome features — DONE
3. ⏳ Block-level mcap timeline for each D-token (to compute exact exit prices and
   train the exit policy) — needs another scan
4. ⏳ Time-of-day feature (block → JST hour) — easy, 30min work

## Files

- `launchpad-snipe/data/kol_d_bsc_profile.csv` — per-token aggregates (4,203 rows)
- `launchpad-snipe/data/kol_d_bsc_summary.txt` — overall stats
- `launchpad-snipe/data/kol_d_playbook.txt` — discriminator analysis
- `launchpad-snipe/data/KOL_D_PLAYBOOK.md` — this file (the playbook)
