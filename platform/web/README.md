# Lumina Web

Next.js dashboard for the Lumina API: live markets, derivatives insight, whale
flow, wallet and token analysis, and an AI copilot.

| Area | Routes |
| --- | --- |
| Overview | `/` dashboard · `/whale-activity` |
| Markets | `/markets/spot` · `/markets/derivatives` |
| Insight | `/insight` and `/insight/{funding, heatmap, liquidation, open-interest, order-flow, strategy, support-resistance}` |
| Analysis | `/wallet-analyzer` · `/token-analyzer` · `/investigate` (wallet clusters, fund flow) |
| AI / bots | `/ai-copilot` · `/bots/trading` |

All data comes from the API through one client (`src/lib/api.ts`) with request
timeouts, retry with backoff and readable error states. Charts are TradingView
Lightweight Charts; wallet and token pages auto-detect the chain from the
address.

```bash
npm ci
npm run dev        # http://localhost:3000
```

`NEXT_PUBLIC_API_URL` points at the API (default `http://localhost:8000/api/v1`).
Other scripts: `npm run build`, `npm start`, `npm run lint`.

Stack: Next.js 16 (App Router, React Compiler) · React 19 · TypeScript 5 · Tailwind CSS 4.
