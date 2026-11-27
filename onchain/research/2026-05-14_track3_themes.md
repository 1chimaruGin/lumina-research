# Track 3: Theme detector — 2026-05-14

Sample: 62,391 tokens with names.
Baseline: 0.40% migration rate, 21.58% has_kol_b3 rate

## Theme rankings

| Theme | Tokens | Mig % | Mig lift | KOL % | KOL lift | Avg pump_b3 | Median holders b30 |
|---|---|---|---|---|---|---|---|
| CHINA_POLITICAL 🔥 | 248 | 2.02% | **5.05×** | 27.02% | 1.25× | 1.06 | 1 |
| ASIAN_CULTURE_ZH 🔥 | 3,674 | 0.65% | **1.64×** | 20.93% | 0.97× | 1.06 | 1 |
| FREEDOM_MONEY  | 859 | 0.58% | **1.46×** | 21.07% | 0.98× | 1.07 | 1 |
| BNB_ECOSYSTEM  | 8,986 | 0.56% | **1.39×** | 23.48% | 1.09× | 1.11 | 1 |
| NUMBERS_LOTTERY  | 2,296 | 0.48% | **1.20×** | 21.73% | 1.01× | 1.06 | 1 |
| AI_TECH  | 3,498 | 0.40% | **1.00×** | 22.81% | 1.06× | 1.07 | 1 |
| ANIMAL_CRYPTO 📉 | 1,847 | 0.27% | **0.68×** | 23.23% | 1.08× | 1.05 | 1 |
| MAGA_TRUMP 📉 | 484 | 0.00% | **0.00×** | 20.45% | 0.95× | 1.03 | 1 |
| MEME_CHAR 📉 | 96 | 0.00% | **0.00×** | 17.71% | 0.82× | 1.05 | 1 |
| EXCHANGE_LISTING 📉 | 85 | 0.00% | **0.00×** | 11.76% | 0.55× | 1.04 | 1 |
| SPAM_URL 📉 | 51 | 0.00% | **0.00×** | 19.61% | 0.91× | 1.03 | 1 |

## Per-token CSV

See `2026-05-14_track3_themes.csv` for full per-token theme assignments.

## Reading

- **Mig lift > 1.5×**: theme is significantly enriched for tokens that graduated to PCS (a positive outcome).
- **Mig lift < 0.7×**: theme is a graveyard.
- **KOL lift**: how much more likely tokens of this theme are to attract a named KOL early.

Application: add theme tag as feature in launchpad scorer.