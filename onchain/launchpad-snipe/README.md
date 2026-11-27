# launchpad-snipe — four.meme KOL Front-Run Probe (C++)

Ultra-low-latency mempool probe for four.meme on BSC. Watches magnetic dev wallet token launches, then detects target KOL buy transactions in the **pending** mempool — before confirmation — to measure front-run windows.

## Architecture

```
DevMonitor (WSS eth_subscribe newLogs on PROXY_MANAGER)
    │  TOKEN_CREATE event from a magnetic dev wallet
    ▼
TokenRegistry  (watch_seconds wall-clock TTL)
    │  Token address stored with creation timestamp
    ▼
MempoolListener (WSS eth_subscribe newPendingTransactions, full objects)
    │  Idle when registry empty — zero credits
    │  Connects only during active watch windows
    │  Filters: from=target KOL, to=aggregator, selector=swap() (0x4d819a2a)
    │  Scans calldata for any watched token address
    ▼
Probe hit logged to CSV + stdout
    timestamp_ms, ms_after_create, direction, kol_name, kol_address,
    token_address, dev_name, dev_rank, tx_hash, gas_gwei, value_bnb
```

**Detection latency**: pending tx in mempool → probe hit logged: **< 1 ms** (in-memory filter, no RPC calls during active window).

## Key Contracts

| Contract | Address |
|----------|---------|
| PROXY_MANAGER | `0x5c952063c7fc8610ffdb798152d69f0b9550762b` |
| Aggregator (swap target) | `0x1de460f363af910f51726def188f9004276bf4bc` |
| swap() selector | `0x4d819a2a` |

All KOL buys on four.meme route through the aggregator via GMGN → 4meme path.

## WSS Credit Usage

MempoolListener connects **only when a token is being watched** — zero WSS credits during idle periods. During a 15-second watch window:

- Full-object subscription: ~20 CU per tx × ~1000 tx/s BSC throughput = ~300K CU per token
- QuickNode Builder plan (80M CU/month) covers ~266 watch windows/month

## Setup

### 1. Dependencies

```bash
sudo apt-get install -y \
  libboost-all-dev \
  nlohmann-json3-dev \
  libyaml-cpp-dev \
  libssl-dev \
  cmake g++
```

### 2. Build

```bash
cd launchpad-snipe
mkdir -p build && cd build
cmake .. -DCMAKE_BUILD_TYPE=Release
make -j$(nproc)
```

### 3. Configure

**`.env`** — secrets only (never committed):

```env
QUICKNODE_WSS_URL=wss://your-endpoint.bsc.quiknode.pro/...
QUICKNODE_RPC_URL=https://your-endpoint.bsc.quiknode.pro/...
PRIVATE_KEY=0x...          # executor wallet (for live mode)
OUR_ADDRESS=0x...          # executor wallet address
PUISSANT_URL=https://puissant-bsc.48.club
# BLOCKRAZOR_URL=https://api.blockrazor.xyz
# BLOCKRAZOR_API_KEY=
```

**`config.yaml`** — all non-secret settings:

```yaml
watch_seconds: 15          # Wall-clock TTL after TOKEN_CREATE

kols_file: "/path/to/kols.json"          # [{address, name, groups}]
devs_file: "/path/to/magnetic_devs.json" # [{address, name, groups}]

logging:
  probe_file: "probe_hits.csv"
  timing: true

execution:
  dry_run: true            # true = log only, false = broadcast txs
  trade_amount_bnb: 0.04   # BNB per snipe
  max_gas_gwei: 100        # Hard cap — we use KOL gas+2, capped here
  max_mcap_usd: 6000       # Skip if bonding curve mcap already > $6k
  bnb_price_usd: 600       # For mcap calculation
  kols: ["C", "D"]         # KOL names that trigger execution
```

### 4. Run

```bash
cd launchpad-snipe
./build/sniper                      # uses ./config.yaml
./build/sniper /path/to/config.yaml
```

Example output:

```
╔══════════════════════════════════════════════════════╗
║  launchpad-snipe — KOL Mempool Visibility Probe      ║
║  TOKEN_CREATE → watch window → detect KOL swap()     ║
╚══════════════════════════════════════════════════════╝

[CONFIG] WSS:  wss://proportionate-holy-owl.bsc.quiknode.pro...
[CONFIG] Watch window:  15s
[CONFIG] KOLs (26):  A B C D ...
[CONFIG] Magnetic devs (100): ranks 1–100
[CONFIG] Dry run: YES (no txs sent)
[CONFIG] Exec KOLs:  C D

[MAIN] Dev monitor started
[MAIN] TTL manager started — expiring tokens after 15s
[MAIN] Mempool listener started

[DEV HIT] dev=DevAlpha(#3)  token=0x1a2b3c...  new watch: 1 token(s)
[MEMPOOL] Token watch active — connecting WSS (full objects)
[MEMPOOL] Subscribed (full objects) — zero-latency in-memory filter

[PROBE HIT]  BUY  kol=C  token=0x1a2b3c...  dev=DevAlpha(#3)  ms_after_create=1847  gas=92.0gwei  value=0.0500BNB  tx=0xdeadbeef...

[MEMPOOL] Watch window closed — disconnecting WSS
```

Press **Ctrl+C** to stop cleanly.

## Probe CSV

Every hit is appended to `probe_hits.csv`:

```
timestamp_ms,ms_after_create,direction,kol_name,kol_address,token_address,dev_name,dev_rank,tx_hash,gas_gwei,value_bnb
1744800123456,1847,BUY,C,0x...,0x...,DevAlpha,3,0x...,92.00,0.050000
```

`direction` is `BUY`, `SELL`, or `UNKNOWN`. Same-token rows are typically a buy followed by a sell from the same KOL.

## Direction Classification

- **BUY**: `msg.value > 0` (native BNB sent), or WBNB appears before token in calldata words
- **SELL**: WBNB appears after token in calldata words (token→WBNB)
- **UNKNOWN**: neither WBNB nor token found in calldata

## Files

| File | Purpose |
|------|---------|
| `config.yaml` | All non-secret settings |
| `.env` | RPC URLs, private key, submission endpoints |
| `src/main.cpp` | Entry point, CSV logging, thread wiring |
| `src/config.cpp` | YAML + .env loader |
| `src/dev_monitor.cpp` | WSS log subscriber for TOKEN_CREATE |
| `src/token_registry.cpp` | Thread-safe TTL token store |
| `src/mempool_listener.cpp` | On-demand WSS pending tx filter |
| `include/config.hpp` | Config struct |
| `include/types.hpp` | PendingTx, TokenEntry structs |
| `include/hex_utils.hpp` | Hex helpers |

## KOL wallet files

- `kols.json`: array of `{address, name, emoji, groups}` — all tracked KOLs
- `magnetic_devs.json`: top-100 dev wallets by token launch success (rank 1 = best)

Only KOLs listed in `execution.kols` (config.yaml) will trigger live execution. All KOLs are always visible in probe hits.
