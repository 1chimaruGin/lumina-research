# Lumina

**Crypto market research and trading systems, built and run end to end.** A live
signal pipeline across five exchanges, a full-stack analytics platform, and an
on-chain research programme — with every strategy claim tested out of sample
before it is believed.

<p>
  <img alt="Python" src="https://img.shields.io/badge/Python-3.11+-3776AB?logo=python&logoColor=white">
  <img alt="C++" src="https://img.shields.io/badge/C++-17-00599C?logo=cplusplus&logoColor=white">
  <img alt="Rust" src="https://img.shields.io/badge/Rust-alloy-000000?logo=rust&logoColor=white">
  <img alt="TypeScript" src="https://img.shields.io/badge/TypeScript-5-3178C6?logo=typescript&logoColor=white">
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-0.115-009688?logo=fastapi&logoColor=white">
  <img alt="Next.js" src="https://img.shields.io/badge/Next.js-16-000000?logo=nextdotjs&logoColor=white">
  <img alt="scikit-learn" src="https://img.shields.io/badge/scikit--learn-GBM-F7931E?logo=scikitlearn&logoColor=white">
  <img alt="DuckDB" src="https://img.shields.io/badge/DuckDB-lake-FFF000?logo=duckdb&logoColor=black">
  <img alt="ClickHouse" src="https://img.shields.io/badge/ClickHouse-on--chain-FFCC01?logo=clickhouse&logoColor=black">
</p>

| | |
| --- | --- |
| **Live system** | Detects minute-level volume spikes on Binance, Bybit, OKX, Aster and Hyperliquid; scores each one with a quantile gradient-boosting model retrained monthly; serves a dashboard and Telegram alerts; paper-trades an exit agent beside it. Supervised by cron since Oct 2026. |
| **Research discipline** | 53 hypotheses pre-registered with pass/kill criteria written *before* results; judged walk-forward, by first-touch outcome, at equal trade counts, with day-level bootstrap intervals. Most failed, and the ledger records each verdict. |
| **Scale** | 15k+ scored spike episodes (Dec 2024 – Sep 2026) from minute bars on ~450 perpetuals; 1.3 M tokens / 72 M events of BNB Chain launch history. |
| **Systems** | Sub-millisecond C++ mempool listener · LightGBM compiled to C with treelite · Rust adversarial testnet harness · async FastAPI with cache warming and rate limits · Next.js 16 dashboard. |

## Selected findings

**The scorer finds movement, not direction.** Its top picks hit +50% far more
often than random spiked coins — and −20% far more often too. A symmetric barrier
race (does +X% come before −X%?) shows why: identical to random at every
distance. Every later study is checked against this test first.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/direction-dark.svg">
  <img alt="Grouped bars: share of trades where the up-barrier is touched first, model picks vs random spiked coins. ±10%: 49.0 vs 47.7; ±20%: 54.8 vs 54.0; ±30%: 69.8 vs 69.7; ±50%: 83.8 vs 83.6." src="docs/assets/direction-light.svg" width="760">
</picture>

**Exchange announcements pay — for about three seconds.** On 89 Binance
announcements, trade-level data shows the market reacting ~2.3 s after
publication and finishing within ~10 s. Entering 1 s after publication nets
+12.6% per event after costs; at the pre-registered 5 s the interval crosses
zero. The edge is real and belongs to whoever is fastest.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/latency-dark.svg">
  <img alt="Bars: net return per announcement by entry latency. 1 s +12.59% (95% CI 7.48 to 18.27), 3 s +5.42% (0.95 to 10.75), 5 s +3.04% (−1.48 to 8.56), 10 s +1.26% (−2.48 to 5.36), 60 s +0.50%." src="docs/assets/latency-light.svg" width="760">
</picture>

More, each with its script and verdict in
[`market-intel/RESEARCH.md`](market-intel/RESEARCH.md):

- **Live vs backtest.** October's live alerts returned −1.15% per trade over 114
  trades (36% win) against a 55–59% backtest — outside the interval. Diagnosed as
  a *selection* failure (timeouts, not stops), which redirected the work.
- **Exits are closed in both directions.** A learned position monitor finds real
  information in the price path (+0.21 AUC by hour 8) yet neither cutting losers
  nor extending winners beats a fixed bracket.
- **Look-ahead caught twice.** A "77% accuracy" result was a time-ordinal leak;
  a "+$102k" on-chain backtest used each token's lifetime peak as if known at
  entry. Both retracted in writing.
- **A fine-tuned 8B language model loses to 39 features.** CLM-8B on 7,403 spikes:
  AUC 0.62 vs the GBM's 0.64, worse in every month ([`experiments/`](experiments/)).

## Architecture — market-intel live

```mermaid
flowchart LR
  subgraph Venues
    BN[Binance]
    BY[Bybit]
    OK[OKX]
    AS[Aster]
    HL[Hyperliquid]
  end
  Venues -- websockets --> REC[Recorders<br/>1-min bars · trades]
  REC --> DET[Spike detector<br/>≥50× volume · $ floor]
  REC --> LAKE[(Parquet store<br/>DuckDB catalog)]
  DET --> SC[Quantile GBM scorer<br/>39 features · monthly<br/>walk-forward retrain]
  SC --> UI[Dashboard :8080]
  SC --> TG[Telegram alerts]
  SC --> AG[Shadow agent<br/>trail 15% · learned dump-cut]
  NEWS[Announcement crawlers] --> UI
  LAKE --> RES[Research harness<br/>pre-registered tests]
  RES -. new model each month .-> SC
  CRON[supervise.sh · cron */5] -. restarts, flags stale feeds .-> REC
```

## Repository map

| Folder | What | Status |
| --- | --- | --- |
| [`market-intel/`](market-intel/) | Live spike pipeline (`live/`), research harness (`research/`, 251 scripts by topic), data lake, research ledger | **Running** |
| [`platform/`](platform/) | Lumina analytics app: [`api/`](platform/api/) FastAPI over ccxt, on-chain APIs and LLMs; [`web/`](platform/web/) Next.js dashboard | Working prototype |
| [`onchain/`](onchain/) | BNB Chain / Ethereum meme-launch research: C++ KOL monitor and mempool sniper, Rust wash-trading harness, datasets, 19 research tracks | Closed — [verdict](onchain/README.md) |
| [`experiments/`](experiments/) | CLM-8B vs the scorer; zero-knowledge proof study code | Closed |
| [`docs/`](docs/) | README charts and the script that renders them | — |

## How claims are tested

From [`market-intel/RESEARCH.md` §0](market-intel/RESEARCH.md), applied to every entry:

1. **Walk-forward only** — a month is scored only by models trained on earlier months.
2. **First-touch outcomes** — a trade wins if the target is hit *before* the stop, not if it "touched +10% at some point".
3. **Equal trades per day** — a filter must beat the plain scorer at the same trade count; raising a base rate by trading less is not an edge.
4. **Day-level bootstrap** — spikes within a day are correlated; an interval that includes zero is "cannot tell apart".
5. **Pre-register** the arm, threshold and kill criterion before looking.
6. **Only information known at the decision minute** may enter a model.

## Running

```bash
# market-intel live app (dashboard on :8080)
cd market-intel && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./live/run.sh start

# platform
cd platform/api && docker compose up -d && pip install -r requirements.txt && uvicorn app.main:app --port 8000
cd platform/web && npm ci && npm run dev

# regenerate the charts above
market-intel/.venv/bin/python docs/charts/make_charts.py
```

Market data, models and secrets are not in the repository; each folder's README
says what it expects on disk.
