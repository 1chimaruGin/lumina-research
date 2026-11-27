# Launch-Health Checker — design

Real-time per-token risk/quality scoring at launch (block 0 to ~30s).

## Purpose

When a watched dev launches a new token, score the launch BEFORE entering. Filters
out scams (bundle/rug-pattern/poor-distribution) and identifies high-quality launches.

This is the **third multiplier** in the entry-score formula:

```
entry_score = dev_composite_score × theme_multiplier(name) × launch_health_score
```

dev_composite × theme_mult is what we already have. launch_health adds REAL-TIME
per-token signals that the precomputed scores can't see.

## Scoring components

Each component returns a float in [0.0, 1.0]:

### 1. holders_score
Distinct non-dev buyers in first N blocks. More holders = real interest.

```
n_holders_b3   = unique non-dev buyers within first 3 blocks
n_holders_b10  = ditto within 10 blocks
n_holders_b30  = ditto within 30 blocks

holders_score = sigmoid((n_holders_b10 - 5) / 3)   # ~0 at 0 holders, ~1 at 15+
```

Validation in dev_scoring: avg `holders_b30` for top-decile devs is much higher
than mid-tier (need to recompute precisely from data).

### 2. distribution_score
Top-1 holder concentration. Single whale > 50% = bundle/rug pattern → low score.

```
top1_pct = max_token_balance_among_buyers / total_supply

distribution_score = 1.0       if top1_pct ≤ 5%   (healthy)
                   = 0.5       if top1_pct 5-15%
                   = 0.0       if top1_pct > 15%  (whale risk)
```

Note: "balance" here = sum of buys − sum of sells per buyer (bonding-curve native).

### 3. bundle_score
Detect sybil farming: multiple wallets buying in the SAME BLOCK with similar amounts.

```
bundle_buyers_b1 = count of distinct non-dev buyers in block 1 (first block after dev seed)

if bundle_buyers_b1 >= 5: bundle_score = 0.0  (sybil farm — coordinated buy)
elif bundle_buyers_b1 == 0: bundle_score = 1.0  (no rush, pure organic)
else: linear blend
```

Bundle detection is intentionally aggressive — we'd rather miss a real-organic
launch than enter a sybil-farmed rug. Already validated as anti-signal in
research: `bnb_season` themed tokens have lift = −11.5 pp.

### 4. velocity_score
Block-over-block buyer rate. Sustained interest = real, slowing-down = dying.

```
velocity_b3_to_b10 = n_holders_b10 - n_holders_b3   # new buyers in blocks 4-10
velocity_score = clamp(velocity_b3_to_b10 / 8, 0, 1)
```

### 5. dev_sell_score
Dev selling within first 30s = rug. Auto-skip.

```
if dev_sold_in_first_134_blocks: dev_sell_score = 0.0   (auto-veto)
else: dev_sell_score = 1.0
```

### 6. name_score
Already covered by theme_multiplier in the parent formula. Not re-scored here.

## Combined launch_health_score

```
launch_health_score = (
    holders_score      × 0.25
  + distribution_score × 0.25
  + bundle_score       × 0.20
  + velocity_score     × 0.15
  + dev_sell_score     × 0.15
)
```

Sum = 1.0 cap. Auto-veto on dev_sell_score = 0 (overrides everything).

## Integration with entry decision

```python
def should_enter(token):
    if dev_score < DEV_THRESHOLD:
        return False
    health = launch_health(token, current_block)
    if health.dev_sold:
        return False                    # hard veto
    score = (
        dev_composite_score
        * theme_multiplier(token.name)
        * health.combined()
    )
    if score < ENTRY_THRESHOLD:
        return False
    if current_block - token.create_block > MAX_ENTRY_AGE_BLOCKS:
        return False                    # stale, missed it
    return True
```

## Modes of operation

### Backtest mode
Compute health metrics from `lumina.token_buyers` for any historical token at
a chosen block-offset. Used to:
- Validate launch_health distinguishes good/bad outcomes
- Tune component weights
- Tune individual thresholds

### Live mode
WSS-driven. Maintain a per-token state machine:
- on_event(buy/sell): update holder counts, balances, distribution, velocity
- Tick every 1s (or every event): compute current launch_health_score
- Expose API: `get_score(token) → {holders_score, distribution_score, ..., combined}`

## Files

```
launch-health/
├── docs/DESIGN.md           this file
├── tools/
│   ├── launch_health.py     core scoring (used by both backtest and live)
│   ├── backtest.py          run scoring on historical tokens, validate
│   └── live_scorer.py       (later) WSS-fed real-time module
└── data/
    └── (backtest output)
```

## Open questions before building

1. **Component weights** — listed weights are first-cut. Need backtest to see if
   `holders` should weight more than `bundle`, etc.
2. **Block offset for scoring** — score at block 3? 10? 30? Each is a different
   trade-off (block 3 = decide fast, block 30 = more info).
3. **Dev_sold cutoff** — 134 blocks (60s) or longer? Dev might sell legitimately
   (taking small profit) without rugging.
4. **Bundle threshold** — 5 simultaneous buyers? Tune via histogram.

We'll answer these via the backtest module before going live.
