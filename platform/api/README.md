# Lumina API

Async FastAPI service behind the Lumina dashboard: multi-exchange market data,
wallet and token analysis, an AI chat layer and a volume-spike scanner.

## Design notes

- **Warm cache, cold-start safe.** A background task refreshes tickers, market
  overview, funding, open interest, cross-exchange whale trades and the spike
  scan every 45 s with `asyncio.gather`, so page loads read from cache. Redis is
  the cache; if Redis or Postgres is down the app falls back to an in-process
  TTL store (`app/db/memcache.py`) instead of failing.
- **Per-route rate limits.** Sliding-window limiter per client IP
  (`app/core/rate_limit.py`) — e.g. 5/min on AI wallet analysis, 10/min on chat —
  so the paid model calls cannot be run up.
- **Spike scanner with a parity check.** `routes/strategy.py` flags Binance
  USDT-M perps where 5-minute volume is ≥100× and 1-minute volume ≥20× their
  10-bar average. `scripts/pine_parity_check.py` replays history and checks the
  Python detector fires on exactly the bars the TradingView indicator
  (`scripts/scalper.pine`) does.
- **Pluggable AI.** Token risk summaries via Claude, wallet behaviour profiling
  and chat via Grok (Claude as fallback), all over plain `httpx`.

## Layout

```text
app/
├── main.py              app factory, CORS, lifespan, cache warmer
├── api/routes/          market · wallet · token · investigate · chat · strategy · bots · ws
├── services/            exchange.py (ccxt: Binance, Bybit, OKX) · claude_ai.py · token_resolver.py
├── core/                config.py (pydantic-settings) · rate_limit.py
├── db/                  database.py (async SQLAlchemy) · redis.py · memcache.py
├── models/  schemas/    SQLAlchemy models and Pydantic schemas
scripts/                 pine_parity_check.py · scanner_smoke.py (hit live exchanges; not unit tests)
docker-compose.yml       Postgres 16 + Redis 7
```

## Endpoints (prefix `/api/v1`)

| Group | Routes |
| --- | --- |
| `/market` | tickers, overview, funding, open-interest, order-flow, whale-trades, ohlcv |
| `/wallet` | analyze, ai-analyze, trader-profile, starred wallets CRUD |
| `/token` | analyze, ai-analysis |
| `/investigate` | ohlcv, wallets, scan, wallet-token-trades |
| `/chat` | chat, insights, market-pulse |
| `/strategy` | alerts, watchlist, config, scanner-status, ohlcv |
| `/bots` | CRUD + toggle |
| WebSocket | `/ws/tickers`, `/ws/whale-alerts`, `/ws/orderflow` |

Interactive docs at `/docs` (Swagger) and `/redoc`; liveness at `/health`.

## Run

```bash
docker compose up -d                      # Postgres + Redis (optional; in-memory fallback)
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env                      # public endpoints work with no keys
uvicorn app.main:app --reload --port 8000
```

Stack: FastAPI 0.115 · Pydantic 2 · SQLAlchemy 2 (asyncpg) · Redis 5 · ccxt 4 · httpx/aiohttp.

Known limits: bots and the strategy watchlist are held in memory (models exist,
persistence is not wired); `routes/wallet.py` is large and due for a split.
