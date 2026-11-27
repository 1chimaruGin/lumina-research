# Lumina Sniper — BSC KOL Copy-Trade Execution Engine

### Technical Architecture Document

**Version 1.0 | C++ Implementation | QuickNode BSC**

---

## 1. Executive Summary

Lumina Sniper is a real-time, low-latency trade execution engine built in C++ targeting the BNB Smart Chain (BSC). Its primary goal is to automatically copy-trade a set of high-signal KOL (Key Opinion Leader) wallets on the Four.meme launchpad by detecting their pending buy transactions in the public mempool and submitting a competing buy transaction that lands in the same block — but ordered **before** the KOL's transaction.

The system is built around a single core insight derived from 90 days of collected trading data: certain KOL wallets on Four.meme have a statistically meaningful edge. Wallet D, for example, shows a ~40% probability of achieving 2x returns after entry. By entering a position just before the KOL's buy executes, Lumina captures the price impact of their trade as an immediate unrealized gain.

---

## 2. Problem Statement

### 2.1 The Opportunity

On BSC's Four.meme launchpad, certain wallets (KOLs) have demonstrated consistent early-entry alpha. When a KOL buys a newly deployed token:

- Their buy transaction moves the price **15–20%** due to low initial liquidity (typical pool: $4–6k mcap)
- The token has a statistically elevated probability of continued appreciation
- The KOL's entry itself acts as a catalyst for further buying from followers

If a system can position itself **before** the KOL's buy executes, it captures that price impact as an instant gain and benefits from the subsequent momentum.

### 2.2 The Challenge

Manually monitoring wallets 24/7 is not feasible. The window to act is approximately **1–3 seconds (need to make configurable. default is 3s)** — the time between a transaction appearing in the public BSC mempool and being confirmed in the next block. Any solution must be fully automated, sub-second in detection, and reliable.

### 2.3 Key Finding: KOL Uses Public Mempool

Critical research confirmed that the target KOL (wallet D) submits transactions through **GMGN.AI's swap proxy contract** (`0x1de460f363AF910f51726DEf188F9004276Bf4bc`), which routes through Four.meme's Token Manager via the standard public BSC mempool. This means:

- D's pending transactions are **visible before block confirmation**
- The token being purchased is encoded at a **fixed byte offset** in the calldata
- Standard gas price priority can be used to **sequence our tx before D's**

---

## 3. System Overview

### 3.1 High-Level Flow


| Step | Event                                          | Actor           | Latency Budget |
| ---- | ---------------------------------------------- | --------------- | -------------- |
| 1    | Dev wallet deploys new token on Four.meme      | Dev Monitor     | < 500ms        |
| 2    | Token address added to active watch registry   | Token Registry  | < 1ms          |
| 3    | Mempool watcher activates for 60-second window | Mempool Watcher | < 1ms          |
| 4    | KOL pending buy tx detected in mempool         | Mempool Watcher | < 50ms         |
| 5    | Calldata decoded, token and buyer verified     | Mempool Watcher | < 2ms          |
| 6    | Snipe transaction built, signed, submitted     | Snipe Executor  | < 10ms         |
| 7    | Both txs land in same block, ours first        | BSC Validator   | ~3s block time |


### 3.2 Architecture Diagram

```
┌─────────────────────────────────────────────────────────────────┐
│                      LUMINA SNIPER (C++)                        │
│                                                                 │
│  QuickNode WSS #1          QuickNode WSS #2                     │
│  (new block headers)       (pending transactions)               │
│        │                          │                             │
│        ▼                          ▼                             │
│  ┌─────────────┐        ┌──────────────────┐                    │
│  │ Dev Monitor │───────►│ Mempool Watcher  │                    │
│  └─────────────┘        └────────┬─────────┘                    │
│        │                         │                              │
│        ▼                         ▼                              │
│  ┌──────────────────┐   ┌──────────────────┐                    │
│  │  Token Registry  │◄──│ Calldata Decoder │                    │
│  │  (active tokens) │   └──────────────────┘                    │
│  └──────────────────┘            │                              │
│                                  ▼                              │
│                       ┌──────────────────┐                      │
│                       │  Snipe Executor  │                      │
│                       │  (sign + submit) │                      │
│                       └────────┬─────────┘                      │
│                                │                                │
│                                ▼                                │
│                    QuickNode HTTP RPC                           │
│                    eth_sendRawTransaction                       │
└─────────────────────────────────────────────────────────────────┘
```

---

## 4. Module Specifications

### Module 1: Dev Monitor

Responsibility: Detect new token deployments by tracked Dev wallets and trigger the mempool watch window.


| Property     | Value                                                              |
| ------------ | ------------------------------------------------------------------ |
| Connection   | QuickNode WSS — `eth_subscribe newHeads`                           |
| Filter logic | Scan each new block for txs where `from == tracked_dev_wallets[]`  |
| On hit       | Extract deployed contract address, push to Token Registry with TTL |
| Thread       | Dedicated thread, blocking WSS read loop                           |
| Fallback     | Reconnect with exponential backoff (max 5s) on WSS drop            |


**Key Logic:** When a new block arrives, iterate over transactions. For each tx where `from` matches a tracked Dev wallet and `to` is null (contract creation), extract the new contract address and register it in the Token Registry.

---

### Module 2: Token Registry

Responsibility: Shared in-memory store of tokens currently being watched.


| Field           | Type             | Description                       |
| --------------- | ---------------- | --------------------------------- |
| `token_address` | string (40 hex)  | The newly deployed token contract |
| `dev_wallet`    | string (40 hex)  | Which Dev wallet deployed it      |
| `activated_at`  | uint64 (unix ms) | Timestamp when watch started      |
| `ttl_ms`        | uint32           | Time-to-live, default 60000ms     |
| `status`        | enum             | `WATCHING` | `SNIPED` | `EXPIRED` |


Thread safety is enforced via `std::shared_mutex`. A background TTL manager thread runs every 1 second and removes `EXPIRED` entries.

---

### Module 3: Mempool Watcher

Responsibility: Monitor all pending BSC transactions, filter for KOL activity on watched tokens, fire snipe signals.


| Property            | Value                                                  |
| ------------------- | ------------------------------------------------------ |
| Connection          | QuickNode WSS — `eth_subscribe newPendingTransactions` |
| Receives            | tx hash only (not full tx data)                        |
| RPC call per tx     | `eth_getTransactionByHash` to fetch full tx            |
| Filter step 1       | `from == KOL wallet` (e.g. D: `0x2cE9D4...`)           |
| Filter step 2       | `to == GMGN proxy` (`0x1de460f3...`)                   |
| Filter step 3       | Extract token address from calldata bytes [8]          |
| Filter step 4       | Check token exists in Token Registry as `WATCHING`     |
| On all filters pass | Push signal to Snipe Executor                          |


**Calldata Decoding:**

The token address is at a fixed offset in the GMGN calldata — no full ABI decoder needed:

```
token_address = calldata[260:292]   // bytes 260–292, address in lower 20 bytes
```

This corresponds to ABI word offset [8] in the `swap(tuple[] descs, ...)` function call.

---

### Module 4: Snipe Executor

Responsibility: Build, sign, and submit the snipe transaction immediately upon signal.


| Property           | Value                                                       |
| ------------------ | ----------------------------------------------------------- |
| Trigger            | Signal from Mempool Watcher (token address + KOL gas price) |
| Transaction target | GMGN proxy or Four.meme Token Manager directly              |
| Gas price strategy | KOL gas price + configurable delta (default +5 Gwei)        |
| Trade value        | Configurable BNB amount per snipe (e.g. 0.05 BNB)           |
| Signing            | Local ECDSA signing with secp256k1                          |
| Submission         | QuickNode HTTP RPC — `eth_sendRawTransaction`               |
| Double-fire guard  | Mark token as `SNIPED` in Token Registry before submission  |
| Timeout            | Log as `FAILED` if no confirmation within 30s               |


**Gas ceiling:** Never submit above configured maximum (default 150 Gwei) regardless of KOL gas price.

---

### Module 5: Config & Risk Manager


| Parameter                | Default      | Description                             |
| ------------------------ | ------------ | --------------------------------------- |
| `dev_wallets[]`          | configurable | Whitelist of Dev wallets to monitor     |
| `kol_wallets[]`          | configurable | Whitelist of KOL wallets to copy-trade  |
| `snipe_amount_bnb`       | 0.05         | BNB amount per snipe trade              |
| `gas_delta_gwei`         | 5            | Gwei added on top of KOL's gas price    |
| `gas_ceiling_gwei`       | 150          | Maximum gas price we will ever pay      |
| `ttl_ms`                 | 60000        | Milliseconds to watch after Dev deploys |
| `max_concurrent_watches` | 10           | Max simultaneous active token watches   |
| `daily_loss_limit_bnb`   | 1.0          | Auto-pause if daily losses exceed this  |


---

## 5. Threading Model


| Thread                      | Role                                | Blocking On        |
| --------------------------- | ----------------------------------- | ------------------ |
| Thread 1 — Dev Monitor      | WSS read loop for new block headers | WSS frame receive  |
| Thread 2 — Mempool Watcher  | WSS read loop for pending tx hashes | WSS frame receive  |
| Thread 3 — RPC Fetcher pool | `eth_getTransactionByHash` calls    | HTTP response      |
| Thread 4 — Snipe Executor   | Event-driven, wakes on signal       | Condition variable |
| Thread 5 — TTL Manager      | Cleanup loop every 1000ms           | `sleep_for`        |


The RPC Fetcher is a thread pool (default 4 threads) for concurrent tx lookups. Results are posted back via a **lock-free SPSC ring buffer** — consistent with Lumina's existing hot path design.

---

## 6. Data Flow Timeline


| Time         | Event                                             | Module          |
| ------------ | ------------------------------------------------- | --------------- |
| T + 0ms      | Dev wallet submits contract deployment tx         | External        |
| T + 100ms    | Dev Monitor detects deployment in new block       | Dev Monitor     |
| T + 101ms    | Token pushed to Token Registry (WATCHING)         | Token Registry  |
| T + 101ms    | Mempool Watcher activates, 60s TTL starts         | Mempool Watcher |
| T + Xms      | KOL submits buy tx via GMGN to public mempool     | External        |
| T + X + 1ms  | Mempool Watcher receives pending tx hash          | Mempool Watcher |
| T + X + 5ms  | `eth_getTransactionByHash` returns full tx        | RPC Fetcher     |
| T + X + 6ms  | from == KOL, calldata decoded, token matched      | Mempool Watcher |
| T + X + 7ms  | Signal sent to Snipe Executor                     | Mempool Watcher |
| T + X + 8ms  | Snipe tx built: KOL gas + 5 Gwei, 0.05 BNB        | Snipe Executor  |
| T + X + 10ms | Snipe tx signed and submitted                     | Snipe Executor  |
| T + X + ~3s  | BSC block sealed — both txs confirmed, ours first | BSC Validator   |


---

## 7. Infrastructure & Dependencies

### 7.1 QuickNode Endpoints


| Purpose                             | Type     | Method                                  |
| ----------------------------------- | -------- | --------------------------------------- |
| Dev Monitor — block subscription    | WSS      | `eth_subscribe(newHeads)`               |
| Mempool Watcher — pending tx stream | WSS      | `eth_subscribe(newPendingTransactions)` |
| Full tx data fetch                  | HTTP RPC | `eth_getTransactionByHash`              |
| Snipe submission                    | HTTP RPC | `eth_sendRawTransaction`                |
| Confirmation check                  | HTTP RPC | `eth_getTransactionReceipt`             |


### 7.2 Key Contract Addresses


| Contract                | Address                                      | Role                               |
| ----------------------- | -------------------------------------------- | ---------------------------------- |
| GMGN Swap Proxy         | `0x1de460f363AF910f51726DEf188F9004276Bf4bc` | KOL tx entry point — filter target |
| Four.meme Token Manager | `0x[from BSCScan]`                           | Underlying DEX                     |


### 7.3 C++ Dependencies

- **WebSocket:** Boost.Beast or uWebSockets
- **HTTP client:** libcurl or Boost.Asio
- **JSON:** nlohmann/json or RapidJSON
- **Crypto/signing:** libsecp256k1 (same as go-ethereum)
- **RLP encoding:** custom or ethash library
- **Threading:** `std::thread`, `std::shared_mutex`, `std::condition_variable`

---

## 8. Gas Cost Analysis

At 90 Gwei (observed KOL gas), a BSC swap uses ~200,000 gas units.


| Trade Size | Trade Value | Gas Cost @ 90 Gwei | Gas % | Viable?    |
| ---------- | ----------- | ------------------ | ----- | ---------- |
| 0.01 BNB   | $6          | ~$10.80            | 180%  | No         |
| 0.05 BNB   | $30         | ~$10.80            | 36%   | Marginal   |
| 0.10 BNB   | $60         | ~$10.80            | 18%   | Acceptable |
| 0.18 BNB   | $108        | ~$10.80            | 10%   | Good       |
| 0.30 BNB   | $180        | ~$10.80            | 6%    | Optimal    |


KOL gas prices vary (observed range: 10–90 Gwei). The system dynamically reads the KOL's gas from their pending tx and adds only the configured delta — it never overpays.

---

## 9. Risks & Limitations


| Risk                         | Impact                            | Mitigation                                                |
| ---------------------------- | --------------------------------- | --------------------------------------------------------- |
| KOL switches to private RPC  | Option 1 impossible               | Fall back to pre-signal prediction from Dev activity      |
| BSC validator reorders txs   | Land after KOL despite higher gas | Evaluate Puissant/48Club bundle submission                |
| Token is a rug / honeypot    | Capital loss                      | Integrate honeypot checker API before execution           |
| Gas price spike              | Trade uneconomical                | Enforce gas ceiling; skip if KOL gas > ceiling            |
| QuickNode WSS disconnect     | Missed signals                    | Exponential backoff reconnect; alert on downtime > 5s     |
| Double-snipe same token      | Wasted gas                        | `SNIPED` status with atomic CAS in Token Registry         |
| Dev deploys many tokens fast | Registry overflow                 | `max_concurrent_watches` limit with oldest-first eviction |


---

## 10. Future Extensions

- **Puissant/48Club bundle submission** — guaranteed tx ordering within a block
- **Pre-signal prediction mode** — trigger from Dev deployment pattern without waiting for KOL mempool tx
- **Multi-KOL support** — extend to wallets A–K from the existing Lumina dataset
- **XGBoost scoring** — score each new token against trained V1 model before deciding to snipe
- **Auto exit** — submit sell tx at configurable take-profit (e.g. 1.8x) or stop-loss (e.g. -30%)
- **ClickHouse logging** — write all snipe attempts and outcomes to Lumina's existing ClickHouse instance

---

## 11. Glossary


| Term      | Definition                                                                |
| --------- | ------------------------------------------------------------------------- |
| BSC       | BNB Smart Chain — EVM-compatible blockchain, ~3 second block times        |
| Four.meme | Meme token launchpad on BSC — primary target platform                     |
| KOL       | Key Opinion Leader — high-signal wallet whose trades are worth copying    |
| Mempool   | Pool of pending (unconfirmed) transactions visible before block inclusion |
| GMGN      | Popular on-chain trading terminal; KOL D uses their swap proxy contract   |
| Gas price | BNB paid per unit of computation; higher gas = higher block priority      |
| Front-run | Landing your tx before another in the same block via higher gas           |
| TTL       | Time-to-live — how long a token stays in the active watch registry        |
| SPSC      | Single Producer Single Consumer — lock-free queue in Lumina's hot path    |
| RPC       | Remote Procedure Call — HTTP interface to BSC node (QuickNode)            |
| WSS       | WebSocket Secure — persistent connection for real-time event streaming    |


---

*Lumina Sniper Architecture v1.0 — Confidential*