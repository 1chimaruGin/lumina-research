# launchpad-snipe — Architecture

## Overview

A five-thread BSC MEV sniper that detects KOL (Key Opinion Leader) mempool buys on
four.meme and front-runs or copies them. An exit system sells positions autonomously
based on configurable price strategies.

---

## Thread Model

```
Thread 1 — DevMonitor (WSS1 / slot 1)
  eth_subscribe("logs") → PROXY_MANAGER TOKEN_CREATE events
  → TokenRegistry.add(token, dev_info)

Thread 2 — MempoolListener (WSS2 / slot 1)
  eth_subscribe("newPendingTransactions") → KOL pending txs
  + eth_getTransactionByHash on-demand (WSS2 / slot 1)
  → on_signal_(ptx, token, entry, ms_after_create)
  → write probe_hits.csv
  → DecisionEngine.evaluate()
  → TxSigner.sign_tx() + Submitter.send()
  → ExitManager.on_buy()

Thread 3 — ConfirmedMonitor (WSS2 / slot 1)
  eth_subscribe("logs") → PROXY_MANAGER events for confirmed KOL txs
  → fallback signal path (COPY mode only)

Thread 4 — PriceTracker (WSS1 / slot 2)
  eth_subscribe("logs") → PROXY_MANAGER TOKEN_PURCHASE + TOKEN_SALE events
  → ExitManager.on_price()

Thread 5 — ExitManager (background)
  sell queue drain + tick loop (max_hold / time_decay)
  → SellEngine.send_approve() + send_sell()
```

### QuickNode WSS Slot Budget

| Endpoint | Max Concurrent | Slot 1 | Slot 2 |
|----------|---------------|--------|--------|
| Owl (wss_url) | 2 | DevMonitor | PriceTracker |
| Uranium (wss_url_2) | 2 | MempoolListener + ConfirmedMonitor | — |

---

## Signal Flow (Buy Path)

```
TOKEN_CREATE log (on-chain)
    ↓  DevMonitor
TokenRegistry.add(token, dev, rank, create_time_ms)

KOL pending tx arrives at mempool
    ↓  MempoolListener
scan_calldata_for_watched(calldata, TokenRegistry)  ← O(N) word scan
classify_direction(calldata, token, value)          ← BUY / SELL / UNKNOWN
ms_after_create = now_ms() - entry.create_time_ms

DecisionEngine.evaluate(ptx, token, entry, ms_after_create)
    Gate 1: kol_name ∈ cfg.execution_kols
    Gate 2: direction == BUY
    Gate 3: ms_after_create ≤ max_ms_after_create
    Gate 4: !PositionManager.is_open(token)
    Gate 5: daily_spent + size < daily_budget_bnb
    Gate 6: fetch_mcap_usd(token) < max_mcap_usd   (RPC, 500ms timeout)
    Boost:  kol_hit_count(token) ≥ 2 → size *= multi_kol_size_multiplier
    Mode:   select_mode(kol_gas_gwei) or cfg.mode override

Decision{TRADE, mode, size_bnb, gas_gwei}
    ↓
NonceManager.next()          ← atomic fetch_add
CalldataBuilder.build_buy()  ← template substitution
TxSigner.sign_tx()           ← RLP + keccak256 + secp256k1
Submitter.send(raw_tx, mode) ← parallel HTTP for FRONT_RUN/FAST_COPY

PositionManager.open(position)
ExitManager.on_buy(token, mode)
```

---

## Exit System Signal Flow

```
TOKEN_PURCHASE / TOKEN_SALE event (WSS1, real-time < 100ms)
    ↓  PriceTracker.handle_log()
price_bnb = totalFunds / tokenReserve   (from event data words [7] / [6])

ExitManager.on_price(token, price_bnb, tokens_amount, bnb_amount, is_sell, actor)
    [runs on PriceTracker thread — fast path, no blocking]
    PositionManager.modify_position(token, lambda):
        ├── if first event AND actor == our_address:
        │       set entry_price, original_tokens, buy_confirmed
        ├── update current_price, peak_price
        └── check_exit(pos, cfg.exit)  →  ExitSignal{exit, fraction, emergency, reason}
    if ExitSignal.exit:  enqueue_sell(token, sig)

ExitManager.run() [Thread 5 — background]
    ├── sell queue drain:
    │       execute_sell(token, fraction, emergency, reason)
    │           SellEngine.send_approve()  if !approved
    │           SellEngine.send_sell(token, remaining * fraction)
    │           PositionManager.modify_position: update remaining_tokens, last_sell_ms
    └── tick every 1s:
            tick_positions()  →  max_hold / time_decay checks
```

---

## Three Trade Modes

| Mode | Entry position | Gas paid | Submit path |
|------|---------------|----------|-------------|
| FRONT_RUN | Before KOL tx | `kol_gas + 2` gwei | QN RPC + Puissant + BlockRazor (parallel) |
| FAST_COPY | After KOL, before copy traders | `fast_copy_gas_gwei` | QN RPC + Puissant + BlockRazor (parallel) |
| COPY | Next available block | `copy_gas_gwei` (5) | QN RPC only |

Mode auto-degrade logic (when `mode: auto`):
```
kol_gas = parse(ptx.gas_price_gwei)

if kol_gas + 2 ≤ front_run_max_gas_gwei  →  FRONT_RUN,  our_gas = kol_gas + 2
elif kol_gas ≤ fast_copy_kol_max         →  FAST_COPY,  our_gas = fast_copy_gas_gwei
else                                      →  COPY,       our_gas = copy_gas_gwei
```

---

## Four Exit Strategies

### progressive_ladder (default)

Two fixed TP levels followed by indefinite continuation levels:
```
levels[0]: price +50%  → sell 20% of original
levels[1]: price +100% → sell 20% of original
continuation:           every additional +50% → sell 5% of original

SL advancement:
  after level 1: SL moves to entry (break-even)
  after level 2: SL moves to +50% (first TP locked), trailing stop armed (30% below peak)
```

### simple

Single TP level, single SL. Sells 100% at TP or SL.

### trailing

Hard SL until `arm_pct` reached, then trailing stop `trail_pct` below peak.

### time_decay

Sells `sell_pct` of original every `interval_sec` seconds. SL overrides.

---

## Data Stores

| Store | Type | Thread-safe | Purpose |
|-------|------|-------------|---------|
| `TokenRegistry` | unordered_map + mutex | yes | Active watch window for dev tokens |
| `PositionManager` | unordered_map + mutex | yes | Open positions, KOL hits, daily spend |
| `NonceManager` | atomic uint64 | yes | Nonce allocation per trade |
| probe_hits.csv | append-only file | main thread only | Audit trail of all KOL signals |

---

## Key Classes and Files

| Class | Header | Source | Role |
|-------|--------|--------|------|
| `Config` | config.hpp | config.cpp | All configuration, parsed from config.yaml + .env |
| `TokenRegistry` | token_registry.hpp | token_registry.cpp | Dev token watch window |
| `DecisionEngine` | decision.hpp | decision.cpp | Gate + mode + size selection |
| `TxSigner` | tx_signer.hpp | tx_signer.cpp | EIP-155 RLP sign via libsecp256k1 |
| `CalldataBuilder` | calldata_builder.hpp | calldata_builder.cpp | Swap calldata templating (buy + sell) |
| `NonceManager` | nonce_manager.hpp | nonce_manager.cpp | Atomic nonce allocation |
| `Submitter` | submitter.hpp | submitter.cpp | Multi-provider HTTP broadcast |
| `PositionManager` | position_manager.hpp | position_manager.cpp | Position lifecycle + KOL hit tracking |
| `PriceTracker` | price_tracker.hpp | price_tracker.cpp | WSS price feed from PROXY_MANAGER events |
| `ExitManager` | exit_manager.hpp | exit_manager.cpp | Exit orchestrator (on_price + sell queue) |
| `SellEngine` | sell_engine.hpp | sell_engine.cpp | ERC20 approve + sign + submit sell |
| `exit_strategies` | exit_strategies.hpp | (header-only) | Pure exit signal logic (all 4 strategies) |

---

## Critical Constants (from bsc-analyzer/include/lumina/fourmeme/constants.h)

```
PROXY_MANAGER   = 0x5c952063c7fc8610ffdb798152d69f0b9550762b
AGGREGATOR      = 0x1de460f363af910f51726def188f9004276bf4bc
TOPIC_TOKEN_CREATE   = keccak("TokenCreate(...)") 
TOPIC_TOKEN_PURCHASE = keccak("TokenPurchase(address,address,...)")
TOPIC_TOKEN_SALE     = keccak("TokenSale(address,address,...)")
CHAIN_ID        = 56 (BSC)
```

---

## PROXY_MANAGER Event Data Layout

All event parameters are non-indexed (in `data` field, not topics).

```
TOKEN_PURCHASE / TOKEN_SALE — data words:
  [0] token        (address)
  [1] actor        (buyer/seller address)
  [2] (padding)
  [3] tokensOut / tokensIn   (uint256, token-wei)
  [4] bnbIn / bnbOut         (uint256, BNB-wei)
  [5] (fee info)
  [6] tokenReserve           (uint256, token-wei)
  [7] totalFunds             (uint256, BNB-wei)

Price = totalFunds / tokenReserve  (BNB per token)
```

---

## Token Amount Precision

Tokens with large supplies (1B+ at 18 decimals = 1e27 wei) exceed `uint64_t` max (~1.8e19).
`CalldataBuilder::make_amount_word()` uses `unsigned __int128` to encode token-wei values
up to 2^128 before packing into the 32-byte ABI word.

---

## TOCTOU Safety

`PositionManager::modify_position<Fn>(token, fn)` applies a lambda atomically under the
internal mutex. Both `on_price()` (PriceTracker thread) and `execute_sell()` (ExitManager
thread) use this pattern exclusively — no get→modify→update races.

---

## Clock Discipline

All timestamps that must be compared against each other use `std::chrono::system_clock`
(UNIX epoch). `steady_clock` is only used for `Timer` (relative elapsed measurements).
`entry_time_ms`, `last_sell_ms`, and `now_ms_exit()` all use `system_clock`.
