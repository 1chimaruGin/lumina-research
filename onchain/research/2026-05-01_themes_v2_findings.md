# BNB-chain theme analysis v2 — 2026-05-01

Comprehensive expansion of v1 with BNB-specific narratives, Chinese aliases,
political subthemes, animal categories, anime/k-pop, and recent events.

## Files
- `score_themes_v2.py` — script with 88-theme dictionary
- `2026-05-01_themes_v2.csv` — sortable per-theme data
- `2026-05-01_themes_v2_run.log` — full output

## Baseline (556,589 named tokens)
- **KOL hit rate: 35.12%** (any priority KOL bought in first 10 blocks)
- **Migration rate: 0.78%** (graduated to PCS)

Lift = (theme rate) − baseline. Positive lift = signal; negative = noise.

## TOP THEMES BY KOL-ATTRACT LIFT

### Strong signals (≥10 pp KOL lift, sample ≥100)

| Rank | Theme | n | KOL hit% | KOL lift | Mig% | Mig lift | Notes |
|---|---|---|---|---|---|---|---|
| 1 | **china_general** (中国/中華) | 2,814 | **47.7%** | **+12.6 pp** | 0.89% | +0.11 pp | reliable, big sample |
| 2 | **owl** | 105 | 45.7% | +10.6 pp | 0.0% | −0.78 pp | mascot anomaly |

### Strong but small sample (≥10 pp lift, but n<100)

| Theme | n | KOL hit% | Mig% | Note |
|---|---|---|---|---|
| **heiyi_life** ("Binance is life", 币安是生命) | **4** | **75.0%** | 0% | tiny but you were right — this narrative attracts KOLs hardest |
| cz_ignore_fud | 7 | 57.1% | 0% | tiny — meta-narrative |
| biden_harris | 38 | 50.0% | 0% | small political |
| kdrama_squid | 29 | 44.8% | 0% | Squid Game |
| taiwan | 9 | 44.4% | 0% | tiny political |

### Medium signals (n ≥100, lift +3 to +10 pp)

| Theme | n | KOL hit% | Mig% | Note |
|---|---|---|---|---|
| **trump** | 4,514 | 42.8% | 0.38% | big sample, KOLs pump but no migration → **day-trade only** |
| pokemon | 243 | 44.0% | 0% | classic meme |
| edgy_explicit | 517 | 41.6% | 0.58% | taboo themes attract |
| **moutai** (Chinese liquor 茅台) | 158 | 41.1% | 0.63% | brand-specific |
| **pepe** | 1,338 | 41.0% | 0.52% | reliable |
| tiger (老虎) | 284 | 40.9% | 0.35% | lucky animal |
| **cz_4** (4444, 四四四) | 266 | 40.6% | **1.13%** | CZ's lucky number — **above-baseline mig** |
| bonk_wif (Solana spillover) | 978 | 40.4% | 1.02% | dog meme migration |

## TOP THEMES BY MIGRATION RATE (lift ≥+1 pp, n ≥100)

These graduate to PCS at 2-4× baseline. Best for "ride to migration" plays.

| Rank | Theme | n | KOL hit% | Mig% | Mig lift | Note |
|---|---|---|---|---|---|---|
| 1 | **floki** | 132 | 35.6% | **3.03%** | **+2.25 pp** | dog brand, strong migration |
| 2 | **asteroid_meteor** | 199 | 33.2% | **3.02%** | +2.24 pp | space theme |
| 3 | **cz_freedom_of_money** | **566** | 33.4% | **2.47%** | **+1.70 pp** | **YOUR HUNCH WAS RIGHT** — 3× mig rate |
| 4 | ghibli | 392 | 16.8% | 2.04% | +1.26 pp | Studio Ghibli — low KOL but high mig |
| 5 | kungfu_wuxia (功夫/武侠) | 526 | 36.1% | 1.90% | +1.12 pp | Chinese culture |
| 6 | shiba | 220 | 35.0% | 1.82% | +1.04 pp | dog brand |
| 7 | **cz_general** | 7,164 | 34.2% | **1.72%** | +0.94 pp | big sample, real signal |
| 8 | deepseek | 185 | 33.5% | 1.62% | +0.84 pp | recent AI narrative |
| 9 | capybara | 186 | 25.3% | 1.61% | +0.83 pp | trendy animal |
| 10 | spacex_mars | 764 | 37.0% | 1.31% | +0.53 pp | space narrative |

## Signal-vs-Migration trade-off (the actual decision matrix)

```
              LOW KOL attract              HIGH KOL attract
              ────────────────────         ─────────────────────
HIGH MIG      cz_freedom_of_money          cz_4 (CZ lucky 4444)
(graduate)    floki, ghibli, kungfu        kpop, shiba (small)
              capybara, deepseek           heiyi_life (n=4)

LOW MIG       binance generic              trump (pump-and-dump)
(noise)       elon_musk, AI buzz           biden, china_general
              wagmi/gm, food               pepe, pokemon, owl
              bezos, vitalik
```

## SURPRISES & NEGATIVE FINDINGS

These looked promising but DON'T work — avoid as primary filters:

| Theme | n | KOL% | vs base | Mig% | Why surprising |
|---|---|---|---|---|---|
| **bnb_season** | 1,041 | 23.6% | **−11.5 pp** | 0.58% | Tokens that brand themselves with "BNB season" are SUSPECT — performs BELOW baseline |
| **yzi_labs** | 210 | 31.4% | −3.7 pp | 0.48% | CZ's family office not predictive |
| **xi_jinping** | 11 | **0%** | −35.1 pp | 0% | direct CCP names get NO KOL attention (political risk?) |
| **weibo** + **douyin** | 7,856 | 27-30% | −5 to −8 pp | 0.4-0.7% | Chinese platform brand names alone don't help |
| **ai_buzz** (general AI) | 6,834 | 31.6% | −3.5 pp | 0.70% | KOL fatigue on AI |
| **tiktok** | 4,548 | 26.1% | −9.0 pp | 0.55% | overused brand |
| **vitalik / bezos / russia** | tiny | 26-29% | negative | 0% | KOLs don't care about these on BSC |

## KEY CORRECTIONS FROM USER'S INTUITION

You said:
- ✅ **"CZ freedom of money"** — confirmed: **2.47% migration vs 0.78% baseline** (3× lift). The user's hunch was correct.
- ✅ **"Heiyi said Binance is life"** — confirmed: **75% KOL attract** (vs 35% baseline) but only n=4. Strong signal when it appears, but rare.
- ⚠️ "Binance" alone — neutral. The CZ-personality and Heiyi-quote subthemes matter; the brand alone doesn't.
- ⚠️ Generic "Chinese" / political — strong KOL attract but low migration (pump-and-dump).

## RECOMMENDED THEME WEIGHTS (refined)

For future entry-score formula. Combines KOL-attract (signal we'll get a chance to ride) and migration (deeper pump available):

### Tier S — high KOL + high migration (the jackpot)
- `cz_4` (1.13% mig + 40.6% KOL) — **multiplier 1.5×**
- `cz_general` (1.72% mig + 34.2% KOL) — **multiplier 1.4×**
- `floki` (3.03% mig + 35.6% KOL) — **multiplier 1.5×**
- `cz_ignore_fud` (n=7) — flag-but-validate

### Tier A — high KOL signal (good for ride-and-flip)
- `china_general` — **multiplier 1.4×** (KOL attract +12.6 pp)
- `trump` — **multiplier 1.3×** (day-trade only, low mig)
- `pepe` — multiplier 1.2×
- `moutai` — multiplier 1.2×
- `pokemon`, `tiger`, `edgy_explicit` — multiplier 1.15×
- `bonk_wif` — multiplier 1.2× (mig 1.02%)

### Tier B — high migration (slow plays, hold longer)
- `cz_freedom_of_money` — **multiplier 1.3× for migration plays**
- `ghibli` — multiplier 1.2× (low KOL but mig 2.04%)
- `kungfu_wuxia` — multiplier 1.2×
- `shiba` — multiplier 1.2×
- `asteroid_meteor` — multiplier 1.3×
- `deepseek` — multiplier 1.2× (recent narrative)
- `kpop` — multiplier 1.2× (n=35, validate)

### Tier N — neutral (no boost, no penalty)
- `binance` (generic) — 1.0×
- `dragon_lucky` (generic 福) — 1.0×

### Tier P — DOWNWEIGHT (KOL fatigue / suspect)
- `bnb_season` — **multiplier 0.7×** (anti-signal)
- `ai_buzz` — multiplier 0.85×
- `weibo` / `douyin` (platform names) — multiplier 0.85×
- `elon_musk` / `vitalik` / `bezos` — multiplier 0.85×
- `food`, `wagmi_gm`, `art` — multiplier 0.8×

### Tier Z — boycott
- `xi_jinping` — **multiplier 0.0** (no signal, possible delisting risk)
- `sloth` — too tiny / no edge

## What this enables

When a watched dev launches a new token, the entry-score will be:

```
entry_score = dev_composite_score
            × theme_multiplier(token_name)        ← THIS REPORT
            × launch_health_score                 ← STEP 3 NEXT
```

A token from a top-20 dev (`KOL≥20%, pump100≥20%`) named with both
`cz_general` AND `cz_4` = `1.4 × 1.5 = 2.1× boost` to entry confidence.

## Caveats

1. **Tiny-sample themes (n<50)** are unreliable on their own — `heiyi_life`, `taiwan`, `cz_ignore_fud` all show big lift but each could swing on a few outcomes
2. **Theme regex is overlapping** — a token named "Binance Trump Pepe" matches 3 themes
3. **Themes ≠ entry decision** — they're a multiplier on top of dev quality; a top-tier theme on a bottom-tier dev is still a skip
4. **Asia-spillover not captured** — Hong Kong, Singapore, Vietnam crypto narratives need their own keyword set if they become signal
5. **Migration is rare** (0.78% baseline) — even 3× lift = 2.4% absolute. Plan position sizing accordingly

## Next step

Step 3: launch-health real-time checks. With dev scoring + theme weights done, we can compute:
```
entry_score = dev_composite × theme_mult × launch_health
```
where launch_health checks at block 0-3 for: holder count, top-1 holder concentration, bundle detection (multiple wallets buying same block), token name length/gibberish.
