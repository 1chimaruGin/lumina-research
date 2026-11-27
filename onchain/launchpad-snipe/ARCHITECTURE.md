# launchpad-snipe — Front-Running Architecture

## Overview

This system monitors dev wallets for new token deployments on four.meme, then watches the mempool for target wallets trying to buy those tokens. When detected, it front-runs by submitting a higher-gas transaction to land first in the block.

## System Flow

```mermaid
flowchart LR
    DevMon["Dev Monitor<br/>(newHeads WSS)"] -->|"token deployed"| Registry["Token Registry<br/>(5 block TTL)"]
    Registry -->|"active tokens"| Mempool["Mempool Watcher<br/>(pending txs WSS)"]
    Mempool -->|"target buying<br/>watched token"| Decode["Calldata Decoder"]
    Decode -->|"token + gas price"| Exec["Snipe Executor"]
    Exec -->|"higher gas"| BSC["BSC Block"]
```

## Components

### 1. Dev Monitor (`dev_monitor.cpp`)

Subscribes to `eth_subscribe("newHeads")` via WSS. For each new block:

1. Call `eth_getBlockByNumber(block, true)` to get full transactions
2. Scan for `from in dev_wallets AND to == null` (contract creation)
3. Fetch receipt to get `contractAddress`
4. Add token to registry with deploy block number

### 2. Token Registry (`token_registry.cpp`)

Thread-safe in-memory store with:

- `add(token, dev, block)` — Register new token
- `is_watching(token)` — Check if token is actively watched
- `try_mark_sniped(token)` — Atomic CAS to claim first front-run
- `expire_old(current_block, max_blocks)` — Remove stale tokens

States: `WATCHING` → `SNIPED` or `EXPIRED`

### 3. Mempool Listener (`mempool_listener.cpp`)

Subscribes to `eth_subscribe("newPendingTransactions", true)` via WSS. For each pending tx:

1. Check `from in target_wallets`
2. Check `to == four.meme_contract`
3. Check `input` starts with `buyTokenAMAP` selector (`0x8a65d34e`)
4. Extract token address from calldata
5. Check `registry.is_watching(token)`
6. If match → fire front-run callback

### 4. Calldata Decoder (`calldata_decoder.hpp`)

Parses `buyTokenAMAP(uint256 origin, address token, uint256 funds, uint256 minAmount)`:

```
bytes 0-3:   selector (0x8a65d34e)
bytes 4-35:  origin (uint256)
bytes 36-67: token (address, lower 20 bytes)
bytes 68-99: funds (uint256)
bytes 100-131: minAmount (uint256)
```

### 5. Front-Run Executor (`main.cpp::on_front_run_signal`)

When a signal is received:

1. Parse target's gas price and value from pending tx
2. Calculate `our_gas = target_gas + gas_boost_gwei`
3. Cap at `gas_ceiling_gwei`
4. In paper mode: log to CSV
5. In live mode: build and send `buyTokenAMAP` with higher gas

## Data Flow Detail

```
Block N confirmed
    │
    ▼
Dev Monitor receives newHeads notification
    │
    ▼
eth_getBlockByNumber(N, true)
    │
    ▼
Scan txs: from=Dev, to=null?  ──────────────────┐
    │                                            │
    │ YES                                        │ NO
    ▼                                            │
eth_getTransactionReceipt(tx_hash)               │
    │                                            │
    ▼                                            │
Extract contractAddress                          │
    │                                            │
    ▼                                            │
TokenRegistry.add(token, dev, block N)           │
    │◄───────────────────────────────────────────┘
    │
    ▼
Mempool receives pending tx
    │
    ▼
from=Target? to=four.meme? selector=buyTokenAMAP?
    │
    │ YES
    ▼
Calldata decoder extracts token address
    │
    ▼
TokenRegistry.is_watching(token)?  ──────────────┐
    │                                             │
    │ YES                                         │ NO (skip)
    ▼                                             │
TokenRegistry.try_mark_sniped(token)?             │
    │                                             │
    │ YES (first!)                                │ NO (already sniped)
    ▼                                             │
Build our tx: gas = target_gas + boost           │
    │                                             │
    ▼                                             │
eth_sendRawTransaction                            │
    │                                             │
    ▼                                             │
Both txs land in block, ours FIRST               │
```

## Threading Model

```
┌─────────────────────────────────────────────────────────────┐
│                        main thread                          │
│  - Config loading                                           │
│  - Executor initialization                                  │
│  - Signal handling (SIGINT/SIGTERM)                         │
│  - Shutdown coordination                                    │
└─────────────────────────────────────────────────────────────┘
        │
        │ spawns
        ▼
┌─────────────────┐  ┌─────────────────┐  ┌─────────────────┐
│  dev_thread     │  │  ttl_thread     │  │ mempool_thread  │
│                 │  │                 │  │                 │
│  DevMonitor.run │  │  registry       │  │ MempoolListener │
│  - WSS newHeads │  │  .expire_old()  │  │  .run()         │
│  - scan blocks  │  │  every 1s       │  │  - WSS pending  │
│  - add tokens   │  │                 │  │  - filter/match │
└─────────────────┘  └─────────────────┘  └─────────────────┘
        │                    │                    │
        │                    │                    │
        └────────────────────┼────────────────────┘
                             │
                             ▼
                    ┌─────────────────┐
                    │ TokenRegistry   │
                    │ (shared_mutex)  │
                    │ - add()         │
                    │ - is_watching() │
                    │ - try_mark_     │
                    │   sniped()      │
                    │ - expire_old()  │
                    └─────────────────┘
```

## Configuration

```yaml
# Target wallets to front-run
targets:
  - address: "0x..."
    name: "KOL_A"

# Dev wallets to monitor
dev_wallets:
  - address: "0x..."
    name: "Dev1"

# Front-running settings
front_run:
  watch_blocks: 5        # TTL after deployment
  max_entry_mcap: 9000   # Skip if mcap > $9k (future)
  gas_boost_gwei: 5      # Add to target's gas
  gas_ceiling_gwei: 150  # Max gas we'll pay
```

## Latency Analysis

| Stage | Latency |
|-------|---------|
| newHeads notification | ~50-100ms after block |
| eth_getBlockByNumber | ~10-20ms |
| eth_getTransactionReceipt | ~10-20ms |
| registry.add() | < 1μs |
| Pending tx notification | Real-time (mempool) |
| is_target_tx() check | < 1μs |
| extract_token_from_calldata | < 1μs |
| registry.is_watching() | < 1μs |
| registry.try_mark_sniped() | < 1μs |
| **Total decision time** | **< 10μs** |
| eth_sendRawTransaction | ~10-40ms |

**Net advantage**: We see the pending tx at the same time as validators start building the block. With higher gas, we land first.

## RPC Cost Analysis (QuickNode)

With native WSS subscriptions (no Streams):

| Operation | Frequency | Credits |
|-----------|-----------|---------|
| `eth_subscribe newHeads` | 1 | 20/call |
| `eth_subscribe newPendingTransactions` | 1 | 20/call |
| `eth_getBlockByNumber` | ~1/3s | 15/call → ~432K/day |
| `eth_getTransactionReceipt` | Per deployment | 15/call |
| `eth_sendRawTransaction` | Per front-run | 250/call |

**Estimated daily cost**: ~500K credits (varies with deployment frequency)

## Files

| File | Purpose |
|------|---------|
| `include/token_registry.hpp` | TokenEntry, TokenRegistry class |
| `src/token_registry.cpp` | Thread-safe implementation |
| `include/dev_monitor.hpp` | DevMonitor class |
| `src/dev_monitor.cpp` | WSS newHeads + block scanning |
| `include/calldata_decoder.hpp` | buyTokenAMAP parser |
| `include/mempool_listener.hpp` | MempoolListener class |
| `src/mempool_listener.cpp` | WSS pending tx subscription |
| `include/config.hpp` | Config, FrontRunConfig structs |
| `src/config.cpp` | YAML parsing |
| `include/types.hpp` | PendingTx, FrontRunSignal |
| `include/executor.hpp` | Executor class |
| `src/executor.cpp` | HTTP RPC client |
| `src/main.cpp` | Thread orchestration, front-run handler |

## Archived (dump/)

Legacy copy-trading code moved to `dump/`:

- `chain_listener.cpp/hpp` — WSS log subscription for confirmed events
- `webhook_server.cpp/hpp` — QuickNode Streams webhook receiver
- `filter.js` — Streams JavaScript filter
