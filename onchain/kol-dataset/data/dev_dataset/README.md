# Dev dataset (KOL trades → token creators → top devs)

This folder holds outputs from [`scripts/build_dev_dataset.py`](../../scripts/build_dev_dataset.py), which links each unique token from `kol_trades.jsonl` to its on-chain **contract creator** (four.meme deployer / `contractCreator`), then ranks creators by how often tracked KOLs bought tokens they deployed.

## Requirements

- **`BSCSCAN_API_KEY` or `ETHERSCAN_API_KEY`** in **`kol-dataset/.env`** for the **Etherscan API v2** path (`https://api.etherscan.io/v2/api` with `chainid=56`). Legacy `api.bscscan.com` V1 is deprecated and will not populate creators.
- **Optional but recommended on free API tiers:** **`QUICK_NODE_BSC_RPC`** or **`QUICKNODE_RPC_URL`** — when v2 returns errors such as “Free API access is not supported for this chain”, the script falls back to JSON-RPC and decodes **four.meme** `TokenCreate` events on the proxy manager (same idea as `analysis/fetch_creators.py`).
- Python 3 with `requests` (same as other `kol-dataset` scripts).

## Run

From repo root:

```bash
cd kol-dataset
python3 scripts/build_dev_dataset.py
```

Common options:

```bash
python3 scripts/build_dev_dataset.py \
  --trades data/raw/kol_trades.jsonl \
  --kols config/kols.json \
  --out-dir data/dev_dataset \
  --sleep 0.22 \
  --max-tokens 50
```

After fixing the fetcher, re-resolve tokens that were cached as empty:

```bash
python3 scripts/build_dev_dataset.py --refresh-missing
```

- `--sleep`: seconds between Etherscan v2 calls (stay under rate limits).
- `--max-tokens`: only resolve the first N unique tokens (quick dry run).
- `--no-kol-filter`: use every row in the JSONL (default: keep rows whose `kol_address` is listed in `kols.json`).
- `--source auto|bscscan|rpc`: `auto` (default) tries v2 then RPC; `bscscan` is API-only; `rpc` skips the API (QuickNode only).
- `--refresh-missing`: removes cache entries that never got a creator, then refetches (use once after migrating off V1).

## Outputs

| File | Description |
|------|-------------|
| `tokens_unique.json` | Sorted list of unique `token_address` values (lowercase). |
| `tokens_with_creator.jsonl` | Per token: `token_address`, `creator_address`, `creation_tx_hash`, `source` (`bscscan_v2`, `fourmeme_rpc`, `rpc_receipt`, or `missing`). |
| `dev_aggregates.csv` | Per creator: `creator`, `unique_tokens`, `unique_kols`, `buy_events`, `unique_tx`. |
| `top100_devs.csv` | Same columns as aggregates, sorted by `buy_events` descending, top 100 only. |
| `cache/bscscan_contract_creation.json` | Resume-safe cache of BscScan responses; safe to keep across runs. |

## Metrics

- **buy_events**: Number of rows in the (filtered) trades file whose `token_address` maps to this creator. Primary sort for `top100_devs.csv`.
- **unique_kols**: Distinct `kol_address` values among those rows.
- **unique_tokens**: Distinct tokens from this creator that appear in those rows.
- **unique_tx**: Distinct `tx_hash` values among those rows.

Creators are resolved with Etherscan v2 `getcontractcreation` when your key supports BSC, otherwise via RPC + **four.meme** proxy `TokenCreate` logs (and a small receipt scan for direct deploys). Tokens that still cannot be resolved are marked `missing` (see optional `error` in the JSON cache file).
