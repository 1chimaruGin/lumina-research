# Track 4: Dev fingerprint clustering — 2026-05-14

Sample: 2,544 devs with ≥3 tokens.

## Tier definitions

- **ALPHA**: migration ≥ 5% AND KOL attract ≥ 40% (rare, high-quality)
- **SOLID**: migration ≥ 1% AND KOL attract ≥ 25%
- **PROVEN**: migration ≥ 0.5%
- **VOLUME_SPAM**: n_tokens ≥ 100 AND migration < 0.5% (factory spam)
- **DUST**: n_tokens < 5 AND migration = 0
- **SPAM**: in _spam_devs blacklist (Track from earlier)
- **OTHER**: everything else

## Tier summary

| Tier | # Devs | # Tokens | Token-weighted mig | KOL attract | Smart-sniper attract |
|---|---|---|---|---|---|
| ALPHA | 2 | 9 | 22.22% | 66.7% | 44.4% |
| SOLID | 5 | 62 | 8.06% | 64.5% | 79.0% |
| PROVEN | 93 | 11,698 | 1.26% | 2.9% | 4.2% |
| VOLUME_SPAM | 125 | 48,141 | 0.13% | 1.7% | 2.6% |
| DUST | 931 | 3,138 | 0.00% | 6.5% | 7.8% |
| SPAM | 75 | 15,339 | 0.44% | 99.2% | 6.8% |
| OTHER | 1,313 | 22,641 | 0.00% | 3.2% | 5.1% |

## Top 30 ALPHA devs (by mig rate)

| Rank | Dev | Tokens | Mig % | KOL attract | Smart-sniper attract |
|---|---|---|---|---|---|
| 1 | `0xfe8d6dd17db7…` | 4 | 25.0% | 50.0% | 25.0% |
| 2 | `0x9ac3960df7eb…` | 5 | 20.0% | 80.0% | 60.0% |

## Top 30 SOLID devs

| Rank | Dev | Tokens | Mig % | KOL attract | Smart-sniper attract |
|---|---|---|---|---|---|
| 1 | `0xe5c1bcf0e2cd…` | 3 | 33.3% | 33.3% | 0.0% |
| 2 | `0x3a8f9f86b0a2…` | 3 | 33.3% | 33.3% | 100.0% |
| 3 | `0x7829cb1ca24d…` | 3 | 33.3% | 33.3% | 0.0% |
| 4 | `0x8556336ecad4…` | 13 | 7.7% | 38.5% | 100.0% |
| 5 | `0xaf8de02b59c4…` | 40 | 2.5% | 80.0% | 82.5% |

## Application

- **ALPHA**: snipe immediately on token creation. Highest signal.
- **SOLID**: require 1+ secondary signal (KOL pre-buy OR fast fill OR theme).
- **PROVEN**: tier filter only, require strong scorer score.
- **VOLUME_SPAM / DUST / SPAM**: hard skip.
- **OTHER**: ignore unless score is very high.