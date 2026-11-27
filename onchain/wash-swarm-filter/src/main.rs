//! wash_swarm_filter — testnet harness to validate wash-swarm detection.
//!
//! Step plan:
//!   1. gen-wallets   create master + trader (Wallet A) + N swarm wallets   <-- done
//!   2. use testnet   BSC testnet (chainId 97)
//!   3. simulate      run the wash swarm
//!   4. baseline      Wallet A enters unprotected and loses
//!   5. filter        implement wash_swarm filter
//!   6. protected     Wallet A consults the filter and skips the rug

mod attacks;
mod filter;
mod rpc;
mod sim;
mod trader;
mod wallets;

use clap::{Parser, Subcommand};
use eyre::Result;
use wallets::{generate, Role, WalletStore};

#[derive(Parser)]
#[command(name = "wsf", about = "Wash-swarm detection testnet harness (BSC testnet only)")]
struct Cli {
    #[command(subcommand)]
    cmd: Cmd,
}

#[derive(Subcommand)]
enum Cmd {
    /// Step 1: generate the wallet set and write wallets.json.
    GenWallets {
        /// Number of wash-swarm wallets to create.
        #[arg(long, default_value_t = 10)]
        count: u32,
        /// Output path for the wallet store.
        #[arg(long, default_value = "wallets.json")]
        out: String,
        /// Refuse to overwrite an existing store unless set.
        #[arg(long)]
        force: bool,
    },
    /// Step 2: verify testnet connectivity + print every wallet balance.
    Check {
        #[arg(long, default_value = "wallets.json")]
        store: String,
        #[arg(long, default_value = rpc::DEFAULT_RPC)]
        rpc: String,
    },
    /// A3 prep: append N sybil/decoy wallets to wallets.json.
    GenSybils {
        #[arg(long, default_value = "wallets.json")]
        store: String,
        #[arg(long, default_value_t = 16)]
        count: u32,
    },
    /// Send tBNB from master to a specific wallet index (top-up).
    Topup {
        #[arg(long, default_value = "wallets.json")]
        store: String,
        #[arg(long, default_value = rpc::DEFAULT_RPC)]
        rpc: String,
        #[arg(long)]
        index: u32,
        #[arg(long, default_value = "0.005")]
        bnb: String,
    },
    /// A3 prep: master sends tBNB to every sybil wallet.
    FundSybils {
        #[arg(long, default_value = "wallets.json")]
        store: String,
        #[arg(long, default_value = rpc::DEFAULT_RPC)]
        rpc: String,
        #[arg(long, default_value = "0.001")]
        each: String,
    },
    /// Step 3b: master fans tBNB out to trader (A) + every swarm wallet.
    Fund {
        #[arg(long, default_value = "wallets.json")]
        store: String,
        #[arg(long, default_value = rpc::DEFAULT_RPC)]
        rpc: String,
        /// tBNB to send Wallet A.
        #[arg(long, default_value = "0.03")]
        trader: String,
        /// tBNB to send each swarm wallet.
        #[arg(long, default_value = "0.01")]
        swarm: String,
    },
    /// Clear mempool-stuck master txs (replace blocked nonces).
    Unstick {
        #[arg(long, default_value = "wallets.json")]
        store: String,
        #[arg(long, default_value = rpc::DEFAULT_RPC)]
        rpc: String,
    },
    /// Step 3c: deploy MockToken + MiniPool and seed liquidity.
    Deploy {
        #[arg(long, default_value = "wallets.json")]
        store: String,
        #[arg(long, default_value = rpc::DEFAULT_RPC)]
        rpc: String,
        /// Total WASH token supply minted to master.
        #[arg(long, default_value = "1000000")]
        supply: String,
        /// tBNB put into the pool as liquidity.
        #[arg(long, default_value = "0.05")]
        liq_bnb: String,
        /// WASH tokens put into the pool as liquidity.
        #[arg(long, default_value = "500000")]
        liq_tokens: String,
        #[arg(long, default_value = "deployment.json")]
        out: String,
    },
    /// Step 3d: run the wash swarm (each wallet buys then sells).
    Swarm {
        #[arg(long, default_value = "wallets.json")]
        store: String,
        #[arg(long, default_value = rpc::DEFAULT_RPC)]
        rpc: String,
        #[arg(long, default_value = "deployment.json")]
        deployment: String,
        /// Buy/sell cycles per wallet.
        #[arg(long, default_value_t = 2)]
        rounds: u32,
        /// tBNB spent per buy.
        #[arg(long, default_value = "0.002")]
        buy_bnb: String,
    },
    /// Run a swarm attack in a chosen mode and log its block window.
    Attack {
        #[arg(long, default_value = "wallets.json")]
        store: String,
        #[arg(long, default_value = rpc::DEFAULT_RPC)]
        rpc: String,
        #[arg(long, default_value = "deployment.json")]
        deployment: String,
        #[arg(long, value_enum)]
        mode: attacks::AttackMode,
        #[arg(long, default_value_t = 2)]
        rounds: u32,
        #[arg(long, default_value = "0.002")]
        buy_bnb: String,
        /// Imbalanced mode: basis points of bag to sell each round (9000 = 90%).
        #[arg(long, default_value_t = 9000)]
        sell_frac_bps: u16,
        #[arg(long, default_value = "attack_log.json")]
        log: String,
    },
    /// Run all detectors on a block range (defaults to the most recent
    /// attack run for `--mode`, or last run of any mode).
    Analyze {
        #[arg(long, default_value = rpc::DEFAULT_RPC)]
        rpc: String,
        #[arg(long, default_value = "deployment.json")]
        deployment: String,
        #[arg(long, default_value = "attack_log.json")]
        log: String,
        /// Pick the window of this attack's most recent run.
        #[arg(long, value_enum)]
        mode: Option<attacks::AttackMode>,
        /// Override: explicit from-block.
        #[arg(long)]
        from_block: Option<u64>,
        /// Override: explicit to-block.
        #[arg(long)]
        to_block: Option<u64>,
    },
    /// Step 5 (legacy): run wash_ratio on a recent block window.
    Filter {
        #[arg(long, default_value = rpc::DEFAULT_RPC)]
        rpc: String,
        #[arg(long, default_value = "deployment.json")]
        deployment: String,
        #[arg(long, default_value_t = 50_000)]
        lookback: u64,
    },
    /// Step 4/6: Wallet A enters. --use-filter skips if flagged; --rug
    /// has the owner drain the pool to realise A's loss.
    TradeA {
        #[arg(long, default_value = "wallets.json")]
        store: String,
        #[arg(long, default_value = rpc::DEFAULT_RPC)]
        rpc: String,
        #[arg(long, default_value = "deployment.json")]
        deployment: String,
        /// tBNB Wallet A spends on the entry.
        #[arg(long, default_value = "0.02")]
        bnb: String,
        /// Step 6: consult wash_swarm_filter before buying.
        #[arg(long)]
        use_filter: bool,
        /// Step 4: owner rugs the pool after A buys.
        #[arg(long)]
        rug: bool,
    },
}

#[tokio::main]
async fn main() -> Result<()> {
    let cli = Cli::parse();
    match cli.cmd {
        Cmd::GenWallets { count, out, force } => gen_wallets(count, &out, force),
        Cmd::GenSybils { store, count } => {
            let mut s = WalletStore::load(&store)?;
            wallets::append_sybils(&mut s, count);
            s.save(&store)?;
            let total_sybils = s.wallets.iter().filter(|w| matches!(w.role, wallets::Role::Sybil)).count();
            println!("Added {count} sybils. Store now has {total_sybils} total.");
            Ok(())
        }
        Cmd::Topup {
            store,
            rpc,
            index,
            bnb,
        } => {
            let s = WalletStore::load(&store)?;
            sim::topup(&s, &rpc, index, &bnb).await
        }
        Cmd::FundSybils { store, rpc, each } => {
            let s = WalletStore::load(&store)?;
            sim::fund_sybils(&s, &rpc, &each).await
        }
        Cmd::Check { store, rpc } => check(&store, &rpc).await,
        Cmd::Fund {
            store,
            rpc,
            trader,
            swarm,
        } => {
            let s = WalletStore::load(&store)?;
            sim::fund(&s, &rpc, &trader, &swarm).await
        }
        Cmd::Unstick { store, rpc } => {
            let s = WalletStore::load(&store)?;
            sim::unstick(&s, &rpc).await
        }
        Cmd::Deploy {
            store,
            rpc,
            supply,
            liq_bnb,
            liq_tokens,
            out,
        } => {
            let s = WalletStore::load(&store)?;
            sim::deploy(&s, &rpc, &supply, &liq_bnb, &liq_tokens, &out).await
        }
        Cmd::Swarm {
            store,
            rpc,
            deployment,
            rounds,
            buy_bnb,
        } => {
            let s = WalletStore::load(&store)?;
            let d = sim::Deployment::load(&deployment)?;
            sim::swarm(&s, &rpc, &d, rounds, &buy_bnb).await
        }
        Cmd::Filter {
            rpc,
            deployment,
            lookback,
        } => {
            let d = sim::Deployment::load(&deployment)?;
            let token = d.token.parse()?;
            let pool = d.pool.parse()?;
            println!("Running wash_swarm_filter on token {token}\n");
            let v = filter::analyze_lookback(&rpc, token, &[pool, alloy::primitives::Address::ZERO], lookback)
                .await?;
            filter::print_verdict(&v);
            Ok(())
        }
        Cmd::Attack {
            store,
            rpc,
            deployment,
            mode,
            rounds,
            buy_bnb,
            sell_frac_bps,
            log,
        } => {
            let s = WalletStore::load(&store)?;
            let d = sim::Deployment::load(&deployment)?;
            attacks::run(mode, &s, &rpc, &d, rounds, &buy_bnb, sell_frac_bps, &log)
                .await
                .map(|_| ())
        }
        Cmd::Analyze {
            rpc,
            deployment,
            log,
            mode,
            from_block,
            to_block,
        } => run_analyze(&rpc, &deployment, &log, mode, from_block, to_block).await,
        Cmd::TradeA {
            store,
            rpc,
            deployment,
            bnb,
            use_filter,
            rug,
        } => {
            let s = WalletStore::load(&store)?;
            let d = sim::Deployment::load(&deployment)?;
            trader::trade_a(&s, &rpc, &d, &bnb, use_filter, rug).await
        }
    }
}

async fn run_analyze(
    rpc: &str,
    deployment: &str,
    log: &str,
    mode: Option<attacks::AttackMode>,
    from_block: Option<u64>,
    to_block: Option<u64>,
) -> Result<()> {
    let d = sim::Deployment::load(deployment)?;
    let token: alloy::primitives::Address = d.token.parse()?;
    let pool: alloy::primitives::Address = d.pool.parse()?;
    let ignore = [pool, alloy::primitives::Address::ZERO];

    let (from, to, label) = match (from_block, to_block) {
        (Some(f), Some(t)) => (f, t, "explicit range".to_string()),
        _ => {
            let l = attacks::AttackLog::load(log)?;
            let run = match mode {
                Some(m) => l
                    .latest(m)
                    .ok_or_else(|| eyre::eyre!("no logged run for mode {m:?}"))?,
                None => l.runs.last().ok_or_else(|| eyre::eyre!("attack log empty"))?,
            };
            (
                run.from_block,
                run.to_block,
                format!("{:?} run {}..{}", run.mode, run.from_block, run.to_block),
            )
        }
    };

    println!("Analyze token {token} over {label}  (pool {pool} ignored)\n");
    let events = filter::fetch_transfers(rpc, token, from, to).await?;
    println!("  fetched {} Transfer events\n", events.len());

    let verdicts = [
        filter::wash_ratio(&events, &ignore),
        filter::coord_cluster(&events, &ignore),
        filter::p2p_ring(&events, &ignore),
        filter::burst(&events, &ignore),
    ];
    for v in &verdicts {
        filter::print_verdict(v);
    }
    let any = verdicts.iter().any(|v| v.hard_reject);
    println!(
        "\n  OVERALL: {}",
        if any { "HARD_REJECT (>=1 detector)" } else { "OK (no detector flagged)" }
    );
    Ok(())
}

async fn check(store_path: &str, rpc_url: &str) -> Result<()> {
    let store = WalletStore::load(store_path)?;
    println!("Connecting to {rpc_url} ...");
    let chain = rpc::Chain::connect(rpc_url).await?;
    let block = chain.block_number().await?;
    println!(
        "Connected: BSC testnet (chainId {}), head block {block}\n",
        rpc::EXPECTED_CHAIN_ID
    );

    let mut funded = 0usize;
    for w in &store.wallets {
        let (bnb, wei) = chain.balance(&w.address).await?;
        let tag = match w.role {
            Role::Master => "master",
            Role::Trader => "trader(A)",
            Role::Swarm => "swarm",
            Role::Sybil => "sybil",
        };
        let mark = if wei > 0 {
            funded += 1;
            "✓"
        } else {
            "·"
        };
        println!("  {mark} [{:>2}] {:<10} {}  {:>14} tBNB", w.index, tag, w.address, bnb);
    }
    println!(
        "\n{}/{} wallets funded. RPC + addresses verified.",
        funded,
        store.wallets.len()
    );
    if funded == 0 {
        println!("Fund the master at https://www.bnbchain.org/en/testnet-faucet, then re-run `wsf check`.");
    }
    Ok(())
}

fn gen_wallets(count: u32, out: &str, force: bool) -> Result<()> {
    if std::path::Path::new(out).exists() && !force {
        eyre::bail!(
            "{out} already exists — refusing to overwrite live keys. Pass --force to regenerate."
        );
    }

    let store = generate(count);
    store.save(out)?;

    let master = store.by_role(Role::Master).next().unwrap();
    let trader = store.by_role(Role::Trader).next().unwrap();
    let swarm: Vec<_> = store.by_role(Role::Swarm).collect();

    println!("Generated wallet store -> {out}");
    println!("  network : {} (chainId {})", store.network, store.chain_id);
    println!("  master  : {}  (funder/deployer)", master.address);
    println!("  trader  : {}  (Wallet A)", trader.address);
    println!("  swarm   : {} wallets", swarm.len());
    for w in &swarm {
        println!("    [{:>2}] {}", w.index, w.address);
    }
    println!();
    println!("Next: fund the master from the BSC testnet faucet:");
    println!("  https://www.bnbchain.org/en/testnet-faucet");
    println!("  master = {}", master.address);

    // sanity: reload and confirm round-trips
    let reloaded = WalletStore::load(out)?;
    assert_eq!(reloaded.wallets.len(), store.wallets.len());
    Ok(())
}
