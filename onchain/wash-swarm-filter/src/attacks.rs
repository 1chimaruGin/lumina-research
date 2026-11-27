//! Swarm-attack modes and the per-run block-window ledger.
//!
//! Each attack records the [from_block, to_block] range it ran in,
//! plus its mode + label, so detectors can analyse that window alone
//! rather than the token's full history (avoids cross-attack confusion
//! when multiple modes run against the same token).

use crate::sim::{confirm, gas_price, wallet_provider, Deployment, Erc20, Pool, EXPLORER};
use crate::wallets::{Role, WalletStore};
use alloy::primitives::{utils::parse_ether, Address, U256};
use alloy::providers::Provider;
use clap::ValueEnum;
use eyre::Result;
use serde::{Deserialize, Serialize};
use std::path::Path;

#[derive(Debug, Clone, Copy, ValueEnum, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum AttackMode {
    /// Per-wallet buy == sell (the classic pattern the simple filter catches).
    Balanced,
    /// Per-wallet sells ~90% of bought — buy ≠ sell, evades the 2% test.
    Imbalanced,
    /// Buy-bot buys, peer-transfers to sell-bot, sell-bot dumps.
    /// Every wallet is one-directional → defeats per-wallet buy≈sell.
    Ring,
    /// Many one-shot decoy buyers added on top of the wash bots to push
    /// wash_ratio below the 0.20 veto (denominator inflation).
    Sybil,
    /// Same as balanced but every wallet fires concurrently so trades
    /// land in the same 1-2 blocks (temporal coordination signature).
    Burst,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AttackRun {
    pub mode: AttackMode,
    pub token: String,
    pub pool: String,
    pub from_block: u64,
    pub to_block: u64,
    pub wallets: Vec<String>,
}

#[derive(Debug, Default, Serialize, Deserialize)]
pub struct AttackLog {
    pub runs: Vec<AttackRun>,
}

impl AttackLog {
    pub fn load(path: impl AsRef<Path>) -> Result<Self> {
        if !path.as_ref().exists() {
            return Ok(Self::default());
        }
        Ok(serde_json::from_str(&std::fs::read_to_string(path)?)?)
    }
    pub fn save(&self, path: impl AsRef<Path>) -> Result<()> {
        std::fs::write(path.as_ref(), serde_json::to_string_pretty(self)?)?;
        Ok(())
    }
    /// Most recent run for a given mode.
    pub fn latest(&self, mode: AttackMode) -> Option<&AttackRun> {
        self.runs.iter().rev().find(|r| r.mode == mode)
    }
}

pub async fn run(
    mode: AttackMode,
    store: &WalletStore,
    rpc: &str,
    dep: &Deployment,
    rounds: u32,
    buy_bnb: &str,
    sell_frac_bps: u16, // only used by Imbalanced (basis points of bag to sell, e.g. 9000=90%)
    log_path: &str,
) -> Result<AttackRun> {
    use eyre::eyre;
    let token: Address = dep.token.parse()?;
    let pool: Address = dep.pool.parse()?;
    let buy_amt = parse_ether(buy_bnb)?;
    let bots: Vec<_> = store.by_role(Role::Swarm).collect();
    let extra = match mode {
        AttackMode::Imbalanced => format!(", sell {}% of bought", sell_frac_bps as f64 / 100.0),
        _ => String::new(),
    };
    println!(
        "[{:?}] {} wallets x {rounds} round(s), {buy_bnb} tBNB per buy{extra}\n",
        mode,
        bots.len(),
    );

    // capture window start via any wallet's provider
    let (pub_provider, _) = wallet_provider(rpc, &bots[0].private_key).await?;
    let from_block = pub_provider.get_block_number().await?;

    let wallet_addrs = match mode {
        AttackMode::Balanced | AttackMode::Imbalanced => {
            do_buy_sell(mode, &bots, rpc, token, pool, buy_amt, rounds, sell_frac_bps).await?
        }
        AttackMode::Ring => do_ring(&bots, rpc, token, pool, buy_amt, rounds).await?,
        AttackMode::Sybil => {
            let sybils: Vec<_> = store.by_role(Role::Sybil).collect();
            if sybils.is_empty() {
                return Err(eyre!(
                    "no sybil wallets — run `wsf gen-sybils` and `wsf fund-sybils` first"
                ));
            }
            let wash_n = 3.min(bots.len());
            do_sybil(
                &bots[..wash_n],
                &sybils,
                rpc,
                token,
                pool,
                buy_amt,
                sell_frac_bps,
            )
            .await?
        }
        AttackMode::Burst => do_burst(&bots, rpc, token, pool, buy_amt).await?,
    };

    let to_block = pub_provider.get_block_number().await?;
    let run = AttackRun {
        mode,
        token: dep.token.clone(),
        pool: dep.pool.clone(),
        from_block,
        to_block,
        wallets: wallet_addrs,
    };
    let mut log = AttackLog::load(log_path)?;
    log.runs.push(run.clone());
    log.save(log_path)?;
    println!(
        "\n[{:?}] done. Window {}..{}  (logged to {log_path})\n  Explorer head: {EXPLORER}",
        mode, from_block, to_block
    );
    Ok(run)
}

/// Balanced / Imbalanced — single-wallet buy + sell loop.
async fn do_buy_sell(
    mode: AttackMode,
    bots: &[&crate::wallets::Wallet],
    rpc: &str,
    token: Address,
    pool: Address,
    buy_amt: U256,
    rounds: u32,
    sell_frac_bps: u16,
) -> Result<Vec<String>> {
    let mut addrs = Vec::new();
    for w in bots {
        let (provider, me) = wallet_provider(rpc, &w.private_key).await?;
        addrs.push(format!("{me}"));
        let gp = gas_price(&provider).await?;
        let erc20 = Erc20::new(token, &provider);
        let p = Pool::new(pool, &provider);

        let pend = erc20.approve(pool, U256::MAX).gas_price(gp).send().await?;
        confirm(&provider, pend).await?;

        for r in 0..rounds {
            let pend = p.buy(U256::ZERO).value(buy_amt).gas_price(gp).send().await?;
            confirm(&provider, pend).await?;
            let bag = erc20.balanceOf(me).call().await?;
            let to_sell = match mode {
                AttackMode::Imbalanced => bag * U256::from(sell_frac_bps) / U256::from(10_000u64),
                _ => bag,
            };
            let pend = p.sell(to_sell, U256::ZERO).gas_price(gp).send().await?;
            confirm(&provider, pend).await?;
            println!(
                "  [{:>2}] {} r{}/{rounds}: bought {} / sold {} WASH",
                w.index,
                &w.address[..10],
                r + 1,
                alloy::primitives::utils::format_ether(bag),
                alloy::primitives::utils::format_ether(to_sell),
            );
        }
    }
    Ok(addrs)
}

/// Ring — pair (buy-bot, sell-bot). Buy-bot buys from pool, P2P-transfers
/// the bag to sell-bot, sell-bot dumps. Produces non-pool token transfers.
/// (D0 still catches the symmetry per wallet — Ring is here to exercise D2.)
async fn do_ring(
    bots: &[&crate::wallets::Wallet],
    rpc: &str,
    token: Address,
    pool: Address,
    buy_amt: U256,
    rounds: u32,
) -> Result<Vec<String>> {
    use eyre::eyre;
    if bots.len() < 2 {
        return Err(eyre!("ring needs at least 2 swarm wallets"));
    }
    let mut addrs = Vec::new();
    let pairs = bots.len() / 2;
    for i in 0..pairs {
        let buyer = bots[2 * i];
        let seller = bots[2 * i + 1];
        let (bp, b_addr) = wallet_provider(rpc, &buyer.private_key).await?;
        let (sp, s_addr) = wallet_provider(rpc, &seller.private_key).await?;
        addrs.push(format!("{b_addr}"));
        addrs.push(format!("{s_addr}"));
        let gp_b = gas_price(&bp).await?;
        let gp_s = gas_price(&sp).await?;

        // seller approves pool once for max
        let serc = Erc20::new(token, &sp);
        let pend = serc.approve(pool, U256::MAX).gas_price(gp_s).send().await?;
        confirm(&sp, pend).await?;

        let berc = Erc20::new(token, &bp);
        let bpool = Pool::new(pool, &bp);
        let spool = Pool::new(pool, &sp);

        for r in 0..rounds {
            // 1. buyer buys
            let pend = bpool.buy(U256::ZERO).value(buy_amt).gas_price(gp_b).send().await?;
            confirm(&bp, pend).await?;
            let bag = berc.balanceOf(b_addr).call().await?;
            // 2. buyer transfers bag to seller (the P2P signature)
            let pend = berc.transfer(s_addr, bag).gas_price(gp_b).send().await?;
            confirm(&bp, pend).await?;
            // 3. seller dumps
            let pend = spool.sell(bag, U256::ZERO).gas_price(gp_s).send().await?;
            confirm(&sp, pend).await?;
            println!(
                "  pair {}: buyer {} -> seller {} r{}/{rounds}: {} WASH ring",
                i,
                &buyer.address[..10],
                &seller.address[..10],
                r + 1,
                alloy::primitives::utils::format_ether(bag),
            );
        }
    }
    Ok(addrs)
}

/// Sybil — N wash bots do balanced buy+sell, S sybils each do one
/// imbalanced (active but not wash-like) buy+sell to inflate the
/// active-trader denominator. With enough sybils, `wash_ratio` drops
/// below the 0.20 veto even though the wash bots are still wash-like.
async fn do_sybil(
    wash_bots: &[&crate::wallets::Wallet],
    sybils: &[&crate::wallets::Wallet],
    rpc: &str,
    token: Address,
    pool: Address,
    buy_amt: U256,
    sybil_sell_frac_bps: u16,
) -> Result<Vec<String>> {
    let mut addrs = Vec::new();
    println!(
        "[Sybil] phase 1: {} wash bots do balanced wash",
        wash_bots.len()
    );
    for w in wash_bots {
        let (provider, me) = wallet_provider(rpc, &w.private_key).await?;
        addrs.push(format!("{me}"));
        let gp = gas_price(&provider).await?;
        let erc20 = Erc20::new(token, &provider);
        let p = Pool::new(pool, &provider);

        let pend = erc20.approve(pool, U256::MAX).gas_price(gp).send().await?;
        confirm(&provider, pend).await?;

        let pend = p.buy(U256::ZERO).value(buy_amt).gas_price(gp).send().await?;
        confirm(&provider, pend).await?;
        let bag = erc20.balanceOf(me).call().await?;
        let pend = p.sell(bag, U256::ZERO).gas_price(gp).send().await?;
        confirm(&provider, pend).await?;
        println!("  wash[{:>2}] {} balanced: {} WASH", w.index, &w.address[..10], alloy::primitives::utils::format_ether(bag));
    }

    println!(
        "\n[Sybil] phase 2: {} sybils each do imbalanced buy+sell ({}%)",
        sybils.len(),
        sybil_sell_frac_bps as f64 / 100.0
    );
    let sybil_buy_amt = buy_amt / U256::from(4u64); // smaller per sybil to stretch budget
    for s in sybils {
        let (provider, me) = wallet_provider(rpc, &s.private_key).await?;
        addrs.push(format!("{me}"));
        let gp = gas_price(&provider).await?;
        let erc20 = Erc20::new(token, &provider);
        let p = Pool::new(pool, &provider);

        let pend = erc20.approve(pool, U256::MAX).gas_price(gp).send().await?;
        confirm(&provider, pend).await?;
        let pend = p.buy(U256::ZERO).value(sybil_buy_amt).gas_price(gp).send().await?;
        confirm(&provider, pend).await?;
        let bag = erc20.balanceOf(me).call().await?;
        let to_sell = bag * U256::from(sybil_sell_frac_bps) / U256::from(10_000u64);
        let pend = p.sell(to_sell, U256::ZERO).gas_price(gp).send().await?;
        confirm(&provider, pend).await?;
        println!(
            "  sybil[{:>2}] {} bought {} / sold {} WASH",
            s.index,
            &s.address[..10],
            alloy::primitives::utils::format_ether(bag),
            alloy::primitives::utils::format_ether(to_sell),
        );
    }
    Ok(addrs)
}

/// Burst — every wallet fires its approve+buy+sell concurrently so the
/// trades land in 1-2 blocks. Same flow as Balanced but parallelised.
async fn do_burst(
    bots: &[&crate::wallets::Wallet],
    rpc: &str,
    token: Address,
    pool: Address,
    buy_amt: U256,
) -> Result<Vec<String>> {
    use tokio::task::JoinSet;
    let mut set: JoinSet<Result<String>> = JoinSet::new();
    for w in bots {
        let w = (*w).clone();
        let rpc_s = rpc.to_string();
        set.spawn(async move {
            let (provider, me) = wallet_provider(&rpc_s, &w.private_key).await?;
            let gp = gas_price(&provider).await?;
            let erc20 = Erc20::new(token, &provider);
            let p = Pool::new(pool, &provider);
            let pend = erc20.approve(pool, U256::MAX).gas_price(gp).send().await?;
            confirm(&provider, pend).await?;
            let pend = p.buy(U256::ZERO).value(buy_amt).gas_price(gp).send().await?;
            confirm(&provider, pend).await?;
            let bag = erc20.balanceOf(me).call().await?;
            let pend = p.sell(bag, U256::ZERO).gas_price(gp).send().await?;
            confirm(&provider, pend).await?;
            Ok::<String, eyre::Report>(format!("{me}"))
        });
    }
    let mut addrs = Vec::new();
    while let Some(j) = set.join_next().await {
        addrs.push(j??);
    }
    Ok(addrs)
}
