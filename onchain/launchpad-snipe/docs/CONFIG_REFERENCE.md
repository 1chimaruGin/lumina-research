# launchpad-snipe — Config Reference

Configuration comes from two sources:
- **config.yaml** — all non-secret settings
- **.env** — secrets (private key, RPC URLs, API keys)

Both files must be in the same directory as `config.yaml`, or `.env` must be in the CWD.

---

## .env File

```
QUICKNODE_BSC_RPC_URL=https://...
QUICKNODE_BSC_WSS_URL=wss://...
QUICKNODE_BSC_RPC_URL_2=https://...      # optional: second endpoint for mempool
QUICKNODE_BSC_WSS_URL_2=wss://...        # optional

PRIVATE_KEY=0x...                        # 32-byte hex, with or without 0x
OUR_ADDRESS=0x...                        # checksummed or lowercase — used for nonce init

PUISSANT_URL=https://...                 # MEV bundle endpoint (required for FRONT_RUN/FAST_COPY)
BLOCKRAZOR_URL=https://...               # optional second MEV endpoint
BLOCKRAZOR_API_KEY=...                   # optional
```

YAML `rpc:` section overrides .env if both are set.

---

## config.yaml Reference

### Top-level

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `watch_seconds` | uint | `60` | Seconds to keep a dev token in the active watch window after `TOKEN_CREATE`. Signals arriving after this window are ignored. |
| `kols_file` | string | `"kols.json"` | Path to JSON file with KOL wallets. Relative to CWD. |
| `devs_file` | string | `"magnetic_devs.json"` | Path to JSON file with magnetic dev wallets. Relative to CWD. |

### `rpc:` (optional)

Override RPC URLs from YAML instead of .env.

| Field | Type | Description |
|-------|------|-------------|
| `rpc.url` | string | HTTP RPC endpoint 1 (owl — dev_monitor) |
| `rpc.wss_url` | string | WSS endpoint 1 (owl — dev_monitor + price_tracker) |
| `rpc.url_2` | string | HTTP RPC endpoint 2 (uranium — mempool_listener) |
| `rpc.wss_url_2` | string | WSS endpoint 2 (uranium — mempool_listener) |

### `contracts:` (optional)

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `contracts.proxy_manager` | address | `0x5c952063c7fc8610ffdb798152d69f0b9550762b` | four.meme PROXY_MANAGER — emits TOKEN_CREATE, TOKEN_PURCHASE, TOKEN_SALE |
| `contracts.aggregator` | address | `0x1de460f363af910f51726def188f9004276bf4bc` | KOL swap aggregator — target for our buy txs |

Do not change these unless four.meme upgrades their contracts.

### `logging:`

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `logging.probe_file` | string | `"probe_hits.csv"` | CSV file for all detected KOL signal events |
| `logging.timing` | bool | `true` | Log microsecond timing for mempool → signal latency |

---

### `execution:`

#### Mode and gas

| Field | Type | Default | Valid values | Description |
|-------|------|---------|--------------|-------------|
| `execution.dry_run` | bool | `true` | `true` / `false` | When true: sign tx and log but do NOT broadcast. **Set false for live trading.** |
| `execution.mode` | string | `"auto"` | `auto` `front_run` `fast_copy` `copy` | `auto` = select mode per signal based on KOL gas price. Override locks all signals to one mode. |
| `execution.front_run_max_gas_gwei` | float | `100` | > 0 | Auto mode: if KOL gas + 2 ≤ this, use FRONT_RUN. Otherwise try FAST_COPY. |
| `execution.fast_copy_gas_gwei` | float | `60` | > 0 | Gas we pay in FAST_COPY mode (gwei). |
| `execution.fast_copy_kol_max` | float | `200` | > front_run_max | Auto mode: if KOL gas > this, degrade to COPY. |
| `execution.copy_gas_gwei` | float | `5` | > 0 | Gas we pay in COPY mode (gwei). BSC minimum is 1; 5 is reliable. |

Mode selection (when `mode: auto`):
```
if kol_gas + 2 ≤ front_run_max_gas_gwei  →  FRONT_RUN,  pay kol_gas + 2
elif kol_gas ≤ fast_copy_kol_max         →  FAST_COPY,  pay fast_copy_gas_gwei
else                                      →  COPY,       pay copy_gas_gwei
```

#### Trade parameters

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `execution.trade_amount_bnb` | float | `0.04` | Base BNB per trade (before multi-KOL boost). |
| `execution.max_mcap_usd` | float | `6000` | Skip if bonding curve market cap (USD) ≥ this. Fetched via `eth_call` on PROXY_MANAGER with 500ms timeout. On timeout, gate is bypassed. |
| `execution.bnb_price_usd` | float | `600` | Used for mcap USD conversion. Update periodically. |

#### Decider gates

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `execution.max_ms_after_create` | uint | `10000` | Skip if KOL buys > N ms after `TOKEN_CREATE`. Prevents sniping cold tokens. |
| `execution.multi_kol_size_multiplier` | float | `2.0` | When 2+ distinct KOLs buy the same token, multiply size by this factor. |
| `execution.daily_budget_bnb` | float | `0.3` | Maximum BNB to spend across all trades per UTC calendar day. Resets at 00:00 UTC. |
| `execution.kols` | list\<string\> | `[]` | KOL names (must match `name` in kols.json) that trigger execution. Empty = probe-only mode (no trades). |

#### Calldata template

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `execution.calldata_template` | string | `""` | Full hex calldata from a real KOL buy tx. Source: `python3 tools/decode_calldata.py <buy_tx_hash>` |
| `execution.calldata_token_word` | int | `-1` | 0-based index of the 32-byte word in calldata that holds the token address. |

Both must be set for live buy execution. If either is empty/−1, DecisionEngine will not fire.

---

### `exit:`

#### Shared exit settings

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `exit.strategy` | string | `"progressive_ladder"` | `progressive_ladder` `simple` `trailing` `time_decay` |
| `exit.sell_gas_gwei` | float | `5` | Gas for all exit sell txs (gwei). Always minimum — exits don't need to race. |
| `exit.sell_gas_limit` | uint | `150000` | Gas limit for exit sell txs. |
| `exit.kol_sell_exit` | bool | `true` | Emergency exit when any tracked KOL sells the same token. |

#### Sell calldata template (required for live exits)

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `exit.sell_template` | string | `""` | Full hex calldata from a real KOL sell tx. Source: `python3 tools/decode_calldata.py <sell_tx_hash> --type sell` |
| `exit.sell_token_word` | int | `-1` | 0-based word index of token address in sell calldata. |
| `exit.sell_amount_word` | int | `-1` | 0-based word index of token amount (uint256, wei) in sell calldata. |

Until all three are set, `cfg.exit.sell_ready()` returns false and `execute_sell()` skips with a warning.

---

#### `exit.ladder:` — progressive_ladder strategy

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `ladder.levels[].trigger_pct` | float | — | % gain from entry to trigger this TP level. |
| `ladder.levels[].sell_pct` | float | — | % of **original** token balance to sell at this level. |
| `ladder.continuation_step_pct` | float | `50.0` | After all `levels[]` are exhausted: trigger every additional N% gain. |
| `ladder.continuation_sell_pct` | float | `5.0` | % of original tokens to sell at each continuation level. |
| `ladder.sl_pct` | float | `-40.0` | Initial hard stop-loss: sell 100% if price drops this % below entry. Valid range: (−100, 0]. |
| `ladder.sl_to_breakeven` | bool | `true` | After level 1 hit: advance SL to entry price (break-even). |
| `ladder.sl_to_first_tp` | bool | `true` | After level 2 hit: lock SL at `levels[0].trigger_pct` gain and arm trailing stop. |
| `ladder.trail_pct` | float | `30.0` | Trailing stop: exit if price drops N% below peak (armed after level 2). |
| `ladder.min_sell_value_bnb` | float | `0.002` | Skip a partial sell if expected BNB proceeds < this. Avoids dust sells with high gas overhead. |
| `ladder.min_remaining_pct` | float | `3.0` | If remaining tokens < N% of original, sell all and close position. |
| `ladder.max_hold_sec` | uint | `90` | Hard time-out: if position still open after N seconds from entry, sell 100% and close. |

Default `levels[]` if not configured:
```yaml
- trigger_pct: 50.0
  sell_pct: 20.0
- trigger_pct: 100.0
  sell_pct: 20.0
```

---

#### `exit.simple:`

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `simple.tp_pct` | float | `50.0` | Sell 100% if price is ≥ entry × (1 + tp_pct/100). |
| `simple.sl_pct` | float | `-40.0` | Sell 100% (emergency) if price ≤ entry × (1 + sl_pct/100). |

---

#### `exit.trailing:`

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `trailing.trail_pct` | float | `30.0` | Sell 100% if price drops N% below `peak_price`. |
| `trailing.arm_pct` | float | `20.0` | Trailing stop only arms after price is N% above entry. |
| `trailing.sl_pct` | float | `-40.0` | Hard SL before trailing arms. Valid range: (−100, 0]. |

---

#### `exit.time_decay:`

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `time_decay.interval_sec` | uint | `10` | Sell every N seconds. |
| `time_decay.sell_pct` | float | `10.0` | Sell N% of original tokens per interval. |
| `time_decay.sl_pct` | float | `-40.0` | Emergency full exit if price drops below SL. |

---

## Wallet JSON format

**kols.json** (KOL watch list):
```json
[
  {"address": "0x...", "name": "Alice", "emoji": "🦁", "groups": ["kol"]},
  ...
]
```

**magnetic_devs.json** (dev wallet watch list):
```json
[
  {"address": "0x...", "name": "DevAlpha", "rank": 1},
  ...
]
```
Rank is assigned by array order (1-based). First entry = rank 1 = highest priority dev.

---

## Minimal Probe-Only config.yaml

```yaml
watch_seconds: 15
kols_file: "../kols.json"
devs_file: "../magnetic_devs.json"
logging:
  probe_file: "probe_hits.csv"
  timing: true
execution:
  dry_run: true
  kols: []   # empty = probe only
```

---

## Minimal Live config.yaml (COPY mode, single KOL)

```yaml
watch_seconds: 15
kols_file: "../kols.json"
devs_file: "../magnetic_devs.json"
logging:
  probe_file: "probe_hits.csv"
execution:
  dry_run: false
  mode: copy
  copy_gas_gwei: 5
  trade_amount_bnb: 0.02
  max_mcap_usd: 6000
  bnb_price_usd: 600
  max_ms_after_create: 10000
  daily_budget_bnb: 0.1
  kols: ["Alice"]
  calldata_template: "0x4d819a2a..."
  calldata_token_word: 2
exit:
  strategy: progressive_ladder
  sell_template: "0x..."
  sell_token_word: 1
  sell_amount_word: 3
  ladder:
    levels:
      - trigger_pct: 50.0
        sell_pct: 20.0
      - trigger_pct: 100.0
        sell_pct: 20.0
    sl_pct: -40.0
    max_hold_sec: 90
```
