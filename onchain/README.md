# On-chain: BSC / ETH meme-launch research (Mar – Jun 2026)

Can a retail-sized trader profit from copying the wallets ("KOLs") that move
new meme tokens on BNB Chain's four.meme launchpad? This folder is that
investigation, from a sub-millisecond C++ mempool listener down to the
statistics that ended it.

**Answer: no — and the reason is measurable.** Over 487 days of four.meme
history (1.3 M tokens, 72 M events) the best honest backtest at retail size
(0.03 BNB, 1 gwei) was **+$2.36/day**, 60–80× short of the target. The edge
belongs to whoever lands in the *same block* as the lead wallet, and the most
profitable wallet routes through a private RPC, so its trades never appear in
the public mempool to be followed (0 of 4 observed).

## What was built

| Project | What it is | Stack |
| --- | --- | --- |
| [`bsc-analyzer/`](bsc-analyzer/) | Real-time KOL-buy monitor: decodes four.meme events, scores each token with a LightGBM model compiled to C (treelite), writes datasets and paper trades to ClickHouse | C++17, CMake, Python, ClickHouse |
| [`launchpad-snipe/`](launchpad-snipe/) | Mempool listener and sniper probe (detection < 1 ms), plus the backtest, walk-forward and paper-trading toolkit | C++ (Boost, yaml-cpp), Python |
| [`wash-swarm-filter/`](wash-swarm-filter/) | Adversarial harness on BSC testnet: deploys a token, runs 4 wash/sybil attacks against the detector | Rust (alloy), Solidity |
| [`kol-dataset/`](kol-dataset/) | 5-step pipeline building the labelled KOL trade dataset (fetch → signals → RPC enrich → peaks → finalize) | Python |
| [`research/`](research/) | 19 dated research tracks with a findings note each; [`2026-05-01_FINAL_FINDINGS.md`](research/2026-05-01_FINAL_FINDINGS.md) is the verdict | Python |
| [`tools/`](tools/) | Market-cap formula (matches GMGN within 1%), Dune client, weekly retrain, walk-forward backtests | Python |
| [`dclone-snipe/`](dclone-snipe/), [`eth-meme-snipe/`](eth-meme-snipe/), [`launch-health/`](launch-health/) | Strategy variants: imitate the top KOL; port to Ethereum; launch-quality scorer | Python |
| [`dev-dataset/`](dev-dataset/), [`dune-queries/`](dune-queries/), [`rpc-benchmark/`](rpc-benchmark/) | Token-creator enrichment, Dune SQL, RPC/mempool latency probes | Python, SQL, Bash |

## What the audits caught

The most useful output of this work is the list of backtests that looked
profitable and were not, each caught by a data audit or by live paper trading.

| Headline | What was wrong | Honest number |
| --- | --- | --- |
| "+$102k over 16 weeks" copy strategy | used each token's *lifetime* peak price as if known at entry (look-ahead) | −$30 to −$100/day |
| DCLONE_V1, +$200/day | 75 of 207 "KOL" wallets were token-spam developers buying their own launches | +$9/day |
| `holders_score`, AUC 0.93 | measures whether the rush already happened — tautological | not tradeable |
| Fill-rate signal, 13.6× lift | fires after the pump; entering then pays the top | −$600/day |
| V3 hybrid, +$187/day backtest | did not survive contact with the live market | 3-day paper run, 286 trades: 17.8% win, −$102/day |

What did hold up: lead-wallet ranking by realised P&L, a 3–4× lift from top-decile
developer scores, and entry latency as the dominant variable — on BSC a follower
one block late pays a median **+49%** above the leader's price, on Ethereum
**+10%** (12 trades — a small sample).

## Running things

Scripts expect to be run from this folder (`onchain/`), read RPC endpoints from
`onchain/.env` (not committed) and write outputs to `onchain/data/`,
`onchain/cache/` and `*_result/` (ignored by git). Shared inputs live here:
`kols.json`, `magnetic_devs.json` and the `watchlist_*.json` files.

```bash
cd onchain
python3 launchpad-snipe/tools/live_paper_trade.py --help
cd bsc-analyzer && cmake -B build && cmake --build build -j
cd wash-swarm-filter && cargo build --release
```

This line of work is closed; the code is kept as a record and is not maintained.
The datasets, ClickHouse store and trained models stay on local disk only.
