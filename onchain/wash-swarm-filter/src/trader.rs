//! Wallet A — the honest trader the filter is meant to protect.
//!
//!   step 4 (unprotected): A buys the wash-farmed token, master rugs the
//!                         pool, A's bag is worthless -> A loses ~100%.
//!   step 6 (protected):   A consults wash_swarm_filter BEFORE buying;
//!                         HARD_REJECT -> A skips, spends nothing.

use crate::filter;
use crate::sim::Deployment;
use crate::wallets::{Role, WalletStore};
use alloy::network::EthereumWallet;
use alloy::primitives::{utils::format_ether, utils::parse_ether, Address, U256};
use alloy::providers::{DynProvider, Provider, ProviderBuilder};
use alloy::signers::local::PrivateKeySigner;
use alloy::sol;
use eyre::{eyre, Result};

sol! {
    #[sol(rpc)]
    contract T {
        function approve(address spender, uint256 v) external returns (bool);
        function balanceOf(address a) external view returns (uint256);
        function buy(uint256 minOut) external payable returns (uint256);
        function sell(uint256 tokIn, uint256 minOut) external returns (uint256);
        function rug() external;
    }
}

const MIN_GAS_WEI: u128 = 5_000_000_000;

async fn provider_for(rpc: &str, pk: &str) -> Result<(DynProvider, Address)> {
    let signer: PrivateKeySigner = pk.parse()?;
    let addr = signer.address();
    let provider = ProviderBuilder::new()
        .wallet(EthereumWallet::from(signer))
        .connect(rpc)
        .await?;
    if provider.get_chain_id().await? != 97 {
        return Err(eyre!("not BSC testnet — refusing to act"));
    }
    Ok((provider.erased(), addr))
}

async fn gp(p: &DynProvider) -> Result<u128> {
    Ok(p.get_gas_price().await?.max(MIN_GAS_WEI))
}

async fn confirm(p: &DynProvider, hash: alloy::primitives::B256) -> Result<bool> {
    use std::time::{Duration, Instant};
    println!("    → sent {hash}");
    println!("      {}{hash}", crate::sim::EXPLORER);
    let deadline = Instant::now() + Duration::from_secs(120);
    loop {
        if let Some(r) = p.get_transaction_receipt(hash).await? {
            println!("      ✓ mined in block {}", r.block_number.unwrap_or_default());
            return Ok(r.status());
        }
        if Instant::now() >= deadline {
            return Err(eyre!("tx {hash} not mined in 120s"));
        }
        tokio::time::sleep(Duration::from_secs(3)).await;
    }
}

pub async fn trade_a(
    store: &WalletStore,
    rpc: &str,
    dep: &Deployment,
    bnb: &str,
    use_filter: bool,
    do_rug: bool,
) -> Result<()> {
    let trader = store
        .by_role(Role::Trader)
        .next()
        .ok_or_else(|| eyre!("no trader wallet"))?;
    let master = store
        .by_role(Role::Master)
        .next()
        .ok_or_else(|| eyre!("no master wallet"))?;
    let token: Address = dep.token.parse()?;
    let pool: Address = dep.pool.parse()?;

    // ---- step 6: consult the filter first ----
    if use_filter {
        println!("Wallet A consults wash_swarm_filter before entering {token} ...");
        let v = filter::analyze_lookback(rpc, token, &[pool, Address::ZERO], 50_000).await?;
        filter::print_verdict(&v);
        if v.hard_reject {
            println!(
                "\n>>> Wallet A SKIPS this coin. 0 tBNB spent. Rug avoided.\n    (unprotected run lost ~100% of the buy — see step 4)"
            );
            return Ok(());
        }
        println!("\nFilter says OK — Wallet A proceeds to buy.");
    }

    // ---- step 4: unprotected entry ----
    let (ap, a_addr) = provider_for(rpc, &trader.private_key).await?;
    let before = ap.get_balance(a_addr).await?;
    let buy_amt = parse_ether(bnb)?;
    println!(
        "Wallet A {} buys with {bnb} tBNB (balance {} tBNB) ...",
        a_addr,
        format_ether(before)
    );

    let a_tok = T::new(token, &ap);
    let a_pool = T::new(pool, &ap);
    let g = gp(&ap).await?;
    let pend = a_pool.buy(U256::ZERO).value(buy_amt).gas_price(g).send().await?;
    if !confirm(&ap, *pend.tx_hash()).await? {
        return Err(eyre!("Wallet A buy reverted"));
    }
    let bag = a_tok.balanceOf(a_addr).call().await?;
    println!("  A received {} WASH", format_ether(bag));

    // ---- the rug ----
    if do_rug {
        let (mp, _) = provider_for(rpc, &master.private_key).await?;
        let m_pool = T::new(pool, &mp);
        let mg = gp(&mp).await?;
        let pend = m_pool.rug().gas_price(mg).send().await?;
        confirm(&mp, *pend.tx_hash()).await?;
        println!("  !! pool RUGGED by owner (all liquidity drained)");
    }

    // ---- A tries to exit ----
    let g = gp(&ap).await?;
    let pend = a_tok.approve(pool, bag).gas_price(g).send().await?;
    confirm(&ap, *pend.tx_hash()).await?;
    let recovered = match a_pool.sell(bag, U256::ZERO).gas_price(g).send().await {
        Ok(p) => match confirm(&ap, *p.tx_hash()).await {
            Ok(true) => "sold",
            _ => "sell reverted (no liquidity)",
        },
        Err(_) => "sell reverted (no liquidity)",
    };
    let after = ap.get_balance(a_addr).await?;

    println!("  exit attempt: {recovered}");
    println!("\n=== Wallet A result ===");
    println!("  balance before : {} tBNB", format_ether(before));
    println!("  balance after  : {} tBNB", format_ether(after));
    let lost = before.saturating_sub(after);
    let pct = (lost.to::<u128>() as f64) / (before.to::<u128>().max(1) as f64) * 100.0;
    println!("  net loss       : {} tBNB ({:.1}% of starting balance)", format_ether(lost), pct);
    println!("  still holding   : {} WASH (worthless — pool drained)", format_ether(bag));
    Ok(())
}
