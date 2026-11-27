# Lumina platform

A crypto analytics app: live multi-exchange market data, derivatives insight,
whale flow, wallet and token analysis, and an AI copilot.

| Part | What | Run |
| --- | --- | --- |
| [`api/`](api/) | FastAPI service: ccxt across Binance/Bybit/OKX, on-chain data APIs, Claude and Grok, cache warmer, rate limits, WebSocket streams | `uvicorn app.main:app --port 8000` |
| [`web/`](web/) | Next.js 16 dashboard (React 19, Tailwind 4, Lightweight Charts) | `npm run dev` → :3000 |
| [`docs/`](docs/) | Paid vs free exchange-API cost analysis | — |

The API's spike scanner is the ancestor of [`market-intel`](../market-intel/),
which grew into its own research and live system.
