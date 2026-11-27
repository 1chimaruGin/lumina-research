# wash_swarm_filter

Testnet harness that validates the wash-swarm detector
(`bsc-analyzer/src/fourmeme/token_registry.cpp` `wash_ratio` logic) on
**BSC testnet (chainId 97) only**.

## Attack × Detector matrix (validated 2026-05-20, BSC testnet)

Single layered defense run on the same token; each row is one attack mode
analysed in its own block window (logged in `attack_log.json`).

| Attack | wash_ratio (D0) | coord_cluster (D1) | p2p_ring (D2) | burst (D3) | Overall |
|---|---|---|---|---|---|
| **A1 Imbalanced** (bots sell 90% of bought) | ❌ MISS — ratio 0.000 | ✅ HIT — 10/W | – | – | HARD_REJECT |
| **A2 Ring** (buy-bot → P2P → sell-bot) | ✅ HIT — ratio 0.500 | ✅ HIT — 10/W | ✅ HIT — 10 P2P edges | – | HARD_REJECT |
| **A3 Sybil** (3 wash + 16 imbalanced decoys) | ❌ MISS — **ratio 0.158** (dilution worked) | ✅ HIT — 19/W | – | – | HARD_REJECT |
| **A4 Burst** (10 wallets fire concurrently) | ✅ HIT — ratio 0.600 | ✅ HIT — 10/W | – | ✅ HIT — **6 trades in 1 block** | HARD_REJECT |

`W = 500 blocks` (≈25 min testnet 3s; ≈6 min mainnet 0.75s).

**Key findings:**
- The simple `wash_ratio` filter (D0, the original C++ rule) **misses 2 of 4** attacks (A1, A3). Imbalanced flow and Sybil dilution both defeat it cleanly.
- Adding `coord_cluster` (D1) — N+ wallets first-touching the token within W blocks — **catches every attack in this matrix**. It is the most universal defense.
- `p2p_ring` (D2) and `burst` (D3) provide **topology / temporal specificity** — useful as forensic disambiguation (which kind of swarm) and as backups if attackers can disjoint funders or stretch timing.
- The right deployment is **layered**: D0 + D1 + D2 + D3, OR fail.

## Phase 1 result (validated 2026-05-19)

| Run | Wallet A outcome |
|-----|------------------|
| Step 4 — unprotected | buys 0.02 tBNB → owner rugs → exit reverts → **−0.0206 tBNB (~100% of risk)** |
| Step 5 — filter | 11 active traders, 10 wash-like → **wash_ratio 0.909 > 0.20 → HARD_REJECT** |
| Step 6 — protected | filter consulted first → HARD_REJECT → **A skips, 0 tBNB lost** |

The filter flags all 10 wash bots and does **not** flag Wallet A
(real one-directional buyer).

## Build

```sh
cargo build --release          # bin/solc must already exist (committed)
```

`build.rs` embeds `contracts/build.json`; regenerate that with:

```sh
bin/solc --optimize --combined-json abi,bin --base-path . \
  contracts/MockToken.sol contracts/MiniPool.sol > contracts/build.json
```

## Attack / analyze commands

```sh
./target/release/wsf attack --mode balanced     # baseline (caught by D0)
./target/release/wsf attack --mode imbalanced --sell-frac-bps 9000
./target/release/wsf attack --mode ring
./target/release/wsf gen-sybils --count 16
./target/release/wsf fund-sybils --each 0.003
./target/release/wsf attack --mode sybil --sell-frac-bps 8000
./target/release/wsf attack --mode burst --buy-bnb 0.0005
./target/release/wsf analyze --mode <mode>      # runs all 4 detectors on that run's window
./target/release/wsf topup --index <i> --bnb <amount>   # bail out a drained wallet
```

## Phase 1 step-by-step (baseline harness)

```sh
./target/release/wsf gen-wallets --count 10   # 1: master+trader(A)+10 swarm -> wallets.json
./target/release/wsf check                    # 2: verify chainId 97 + balances
# fund master from https://www.bnbchain.org/en/testnet-faucet
./target/release/wsf fund                     # 3b: master -> trader + swarm
./target/release/wsf deploy                   # 3c: token + pool + seed -> deployment.json
./target/release/wsf swarm                    # 3d: wash buy/sell loop
./target/release/wsf trade-a --rug            # 4: A enters unprotected, loses
./target/release/wsf filter                   # 5: filter verdict
./target/release/wsf trade-a --use-filter --rug  # 6: A consults filter, skips
./target/release/wsf unstick                  # utility: clear mempool-stuck master nonces
```

## Testnet gotchas (cost real debugging time)

- **`eth_gasPrice` on public BSC-testnet RPCs returns 0.1 gwei**, below
  the inclusion minimum → txs sit unmined forever. Floored to 5 gwei in
  `sim.rs::gas_price` / `trader.rs`. (Testnet gas is free, so floor high.)
- A tx stuck at the bad gas price **freezes the whole account behind a
  nonce gap**. `wsf unstick` re-broadcasts each blocked nonce at 5 gwei.
- alloy's pending-tx watcher stalls on RPCs without block filters; we
  poll `get_transaction_receipt` ourselves with a 120s hard timeout.

## Safety

`wallets.json` holds plaintext keys and is git-ignored. Every signing
path asserts chainId == 97 and refuses otherwise. Never reuse these keys
or this code on mainnet.
