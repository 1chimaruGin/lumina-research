//! On-chain actions: fund wallets, deploy token+pool, run the wash swarm.
//! BSC testnet only (chainId 97 is asserted before anything signs).

use crate::rpc::EXPECTED_CHAIN_ID;
use crate::wallets::{Role, WalletStore};
use alloy::network::{EthereumWallet, TransactionBuilder};
use alloy::primitives::{utils::parse_ether, Address, Bytes, B256, U256};
use alloy::providers::{DynProvider, PendingTransactionBuilder, Provider, ProviderBuilder};
use alloy::rpc::types::{TransactionReceipt, TransactionRequest};
use alloy::signers::local::PrivateKeySigner;
use alloy::sol;
use alloy::sol_types::SolValue;
use eyre::{eyre, Result};
use serde::{Deserialize, Serialize};
use std::time::{Duration, Instant};

/// Hard cap on how long we wait for any tx to mine. Public BSC-testnet
/// RPCs sometimes stall alloy's pending-tx watcher, so we poll the
/// receipt ourselves and give up instead of hanging forever.
const TX_TIMEOUT: Duration = Duration::from_secs(120);
const POLL_EVERY: Duration = Duration::from_secs(3);
/// BSC testnet's `eth_gasPrice` can report 0.1 gwei, below the effective
/// inclusion minimum, so txs never mine. Floor it. (Testnet gas is free.)
const MIN_GAS_WEI: u128 = 5_000_000_000; // 5 gwei

/// Node gas price, floored to a value validators will actually include.
pub async fn gas_price(provider: &DynProvider) -> Result<u128> {
    Ok(provider.get_gas_price().await?.max(MIN_GAS_WEI))
}

/// BscScan testnet explorer prefix for a tx hash.
pub const EXPLORER: &str = "https://testnet.bscscan.com/tx/";

/// Poll `get_transaction_receipt` until mined, reverted, or timed out.
/// Prints the tx hash + explorer link live, then the mined block.
async fn poll_receipt(provider: &DynProvider, hash: B256) -> Result<TransactionReceipt> {
    println!("    → sent {hash}");
    println!("      {EXPLORER}{hash}");
    let deadline = Instant::now() + TX_TIMEOUT;
    loop {
        if let Some(r) = provider.get_transaction_receipt(hash).await? {
            if !r.status() {
                return Err(eyre!("tx {hash} reverted on-chain"));
            }
            println!("      ✓ mined in block {}", r.block_number.unwrap_or_default());
            return Ok(r);
        }
        if Instant::now() >= deadline {
            return Err(eyre!(
                "tx {hash} not mined within {}s — check the explorer",
                TX_TIMEOUT.as_secs()
            ));
        }
        tokio::time::sleep(POLL_EVERY).await;
    }
}

/// Await a contract/`send_transaction` pending tx via our own poller.
pub async fn confirm(
    provider: &DynProvider,
    pending: PendingTransactionBuilder<alloy::network::Ethereum>,
) -> Result<TransactionReceipt> {
    let hash = *pending.tx_hash();
    poll_receipt(provider, hash).await
}

include!(concat!(env!("OUT_DIR"), "/bytecode.rs"));

sol! {
    #[sol(rpc)]
    contract Erc20 {
        function approve(address spender, uint256 v) external returns (bool);
        function balanceOf(address a) external view returns (uint256);
        function transfer(address to, uint256 v) external returns (bool);
    }
    #[sol(rpc)]
    contract Pool {
        function seed(uint256 tokAmount) external payable;
        function buy(uint256 minOut) external payable returns (uint256);
        function sell(uint256 tokIn, uint256 minOut) external returns (uint256);
        function rug() external;
        function reserveBNB() external view returns (uint256);
        function reserveTok() external view returns (uint256);
        function spotPriceBNBperTok() external view returns (uint256);
    }
}

#[derive(Debug, Serialize, Deserialize)]
pub struct Deployment {
    pub token: String,
    pub pool: String,
}

impl Deployment {
    pub fn load(path: &str) -> Result<Self> {
        Ok(serde_json::from_str(&std::fs::read_to_string(path)?)?)
    }
}

/// Provider bound to `pk`'s wallet, chain-id-guarded. Type-erased so it
/// can be returned and passed to `sol!` contract instances.
pub async fn wallet_provider(rpc: &str, pk: &str) -> Result<(DynProvider, Address)> {
    let signer: PrivateKeySigner = pk.parse()?;
    let addr = signer.address();
    let wallet = EthereumWallet::from(signer);
    let provider = ProviderBuilder::new().wallet(wallet).connect(rpc).await?;
    if provider.get_chain_id().await? != EXPECTED_CHAIN_ID {
        return Err(eyre!("not BSC testnet — refusing to act"));
    }
    Ok((provider.erased(), addr))
}

/// Deploy raw creation `code` (bytecode ++ abi-encoded ctor args).
async fn deploy_raw(provider: &DynProvider, code: Vec<u8>) -> Result<Address> {
    let gp = gas_price(provider).await?;
    let tx = TransactionRequest::default()
        .with_deploy_code(Bytes::from(code))
        .gas_price(gp);
    let pending = provider.send_transaction(tx).await?;
    let receipt = confirm(provider, pending).await?;
    receipt
        .contract_address
        .ok_or_else(|| eyre!("deployment produced no contract address"))
}

/// Send `bnb` (decimal string, e.g. "0.01") from `from_pk` to `to`.
/// Returns the tx hash string. Uses legacy gas pricing (BSC testnet).
async fn send_bnb(
    rpc: &str,
    from_pk: &str,
    to: Address,
    bnb: &str,
) -> Result<String> {
    let (provider, _) = wallet_provider(rpc, from_pk).await?;
    let gas_price = gas_price(&provider).await?;
    let tx = TransactionRequest::default()
        .to(to)
        .value(parse_ether(bnb)?)
        .gas_price(gas_price);

    let pending = provider.send_transaction(tx).await?;
    let hash = *pending.tx_hash();
    poll_receipt(&provider, hash).await?;
    Ok(hash.to_string())
}

/// Replace any mempool-stuck txs on the master by re-broadcasting each
/// blocked nonce as a high-gas self-transfer, unfreezing the account.
pub async fn unstick(store: &WalletStore, rpc: &str) -> Result<()> {
    let master = store
        .by_role(Role::Master)
        .next()
        .ok_or_else(|| eyre!("no master wallet"))?;
    let (provider, addr) = wallet_provider(rpc, &master.private_key).await?;

    let latest = provider.get_transaction_count(addr).await?;
    let pending = provider.get_transaction_count(addr).pending().await?;
    println!("master {addr}: latest nonce {latest}, pending nonce {pending}");
    if pending <= latest {
        println!("Nothing stuck.");
        return Ok(());
    }

    let gp = gas_price(&provider).await?;
    for nonce in latest..pending {
        let tx = TransactionRequest::default()
            .to(addr)
            .nonce(nonce)
            .gas_limit(21_000)
            .gas_price(gp);
        match provider.send_transaction(tx).await {
            Ok(pend) => {
                let h = *pend.tx_hash();
                println!("  replacing nonce {nonce} @ {} gwei -> {h}", gp / 1_000_000_000);
                poll_receipt(&provider, h).await?;
            }
            Err(e) if e.to_string().contains("nonce too low") => {
                println!("  nonce {nonce} already mined — skipping");
            }
            Err(e) => return Err(e.into()),
        }
    }
    println!("Account unstuck. Re-run `deploy`.");
    Ok(())
}

/// Top up a single wallet by index from the master.
pub async fn topup(store: &WalletStore, rpc: &str, index: u32, bnb: &str) -> Result<()> {
    let master = store
        .by_role(Role::Master)
        .next()
        .ok_or_else(|| eyre!("no master"))?;
    let target = store
        .wallets
        .iter()
        .find(|w| w.index == index)
        .ok_or_else(|| eyre!("no wallet with index {index}"))?;
    println!("Top-up {} <- {bnb} tBNB from master", target.address);
    let to: Address = target.address.parse()?;
    send_bnb(rpc, &master.private_key, to, bnb).await?;
    Ok(())
}

/// A3 prep: master sends `each` tBNB to every sybil wallet.
pub async fn fund_sybils(store: &WalletStore, rpc: &str, each: &str) -> Result<()> {
    let master = store
        .by_role(Role::Master)
        .next()
        .ok_or_else(|| eyre!("no master"))?;
    let sybils: Vec<_> = store.by_role(Role::Sybil).collect();
    if sybils.is_empty() {
        return Err(eyre!("no sybil wallets in store — run `gen-sybils` first"));
    }
    println!("Funding {} sybils with {each} tBNB each from master ...", sybils.len());
    for s in &sybils {
        let to: Address = s.address.parse()?;
        println!("  sybil[{:>2}] {} <- {each} tBNB", s.index, s.address);
        send_bnb(rpc, &master.private_key, to, each).await?;
    }
    Ok(())
}

/// Step 3b: master fans tBNB out to the trader and every swarm wallet.
pub async fn fund(
    store: &WalletStore,
    rpc: &str,
    trader_bnb: &str,
    swarm_bnb: &str,
) -> Result<()> {
    let master = store
        .by_role(Role::Master)
        .next()
        .ok_or_else(|| eyre!("no master wallet"))?;
    let trader = store
        .by_role(Role::Trader)
        .next()
        .ok_or_else(|| eyre!("no trader wallet"))?;
    let swarm: Vec<_> = store.by_role(Role::Swarm).collect();

    println!(
        "Funding from master {} : trader={trader_bnb} tBNB, {} swarm x {swarm_bnb} tBNB",
        master.address,
        swarm.len()
    );

    let to: Address = trader.address.parse()?;
    println!("  trader(A) {} <- {trader_bnb} tBNB", trader.address);
    send_bnb(rpc, &master.private_key, to, trader_bnb).await?;

    for w in &swarm {
        let to: Address = w.address.parse()?;
        println!("  swarm[{:>2}] {} <- {swarm_bnb} tBNB", w.index, w.address);
        send_bnb(rpc, &master.private_key, to, swarm_bnb).await?;
    }

    // report leftover master balance
    let pub_provider = ProviderBuilder::new().connect(rpc).await?;
    let m: Address = master.address.parse()?;
    let left = pub_provider.get_balance(m).await?;
    println!(
        "Done. Master balance remaining: {} tBNB",
        alloy::primitives::utils::format_ether(left)
    );
    Ok(())
}

/// Step 3c: master deploys MockToken + MiniPool and seeds liquidity.
/// Writes the addresses to `out` for later steps.
pub async fn deploy(
    store: &WalletStore,
    rpc: &str,
    supply_tokens: &str,
    liq_bnb: &str,
    liq_tokens: &str,
    out: &str,
) -> Result<()> {
    let master = store
        .by_role(Role::Master)
        .next()
        .ok_or_else(|| eyre!("no master wallet"))?;
    let (provider, deployer) = wallet_provider(rpc, &master.private_key).await?;

    let supply = parse_ether(supply_tokens)?; // 18-decimal token
    let tok_liq = parse_ether(liq_tokens)?;
    let bnb_liq = parse_ether(liq_bnb)?;

    // --- deploy MockToken ---
    let ctor = ("WashTest".to_string(), "WASH".to_string(), supply).abi_encode_params();
    let mut code = alloy::hex::decode(MOCKTOKEN_BIN)?;
    code.extend_from_slice(&ctor);
    let token = deploy_raw(&provider, code).await?;
    println!("MockToken deployed: {token}  (supply {supply_tokens} WASH -> {deployer})");

    // --- deploy MiniPool(token) ---
    let ctor = (token,).abi_encode_params();
    let mut code = alloy::hex::decode(MINIPOOL_BIN)?;
    code.extend_from_slice(&ctor);
    let pool = deploy_raw(&provider, code).await?;
    println!("MiniPool deployed:  {pool}");

    // --- approve + seed ---
    let gp = gas_price(&provider).await?;
    let erc20 = Erc20::new(token, &provider);
    let pend = erc20.approve(pool, tok_liq).gas_price(gp).send().await?;
    confirm(&provider, pend).await?;
    println!("Approved pool for {liq_tokens} WASH");

    let p = Pool::new(pool, &provider);
    let pend = p.seed(tok_liq).value(bnb_liq).gas_price(gp).send().await?;
    confirm(&provider, pend).await?;

    let rb = p.reserveBNB().call().await?;
    let rt = p.reserveTok().call().await?;
    println!(
        "Pool seeded: {} tBNB / {} WASH  (spot {} wei BNB per WASH)",
        alloy::primitives::utils::format_ether(rb),
        alloy::primitives::utils::format_ether(rt),
        p.spotPriceBNBperTok().call().await?
    );

    let d = Deployment {
        token: token.to_string(),
        pool: pool.to_string(),
    };
    std::fs::write(out, serde_json::to_string_pretty(&d)?)?;
    println!("Wrote {out}");
    Ok(())
}

/// Step 3d: every swarm wallet wash-trades — buys then immediately sells
/// ~the same token amount, so per-wallet `buy ≈ sell`. That is exactly
/// the pattern the C++ detector flags (|buy-sell|/max <= 2%).
pub async fn swarm(
    store: &WalletStore,
    rpc: &str,
    dep: &Deployment,
    rounds: u32,
    buy_bnb: &str,
) -> Result<()> {
    let token: Address = dep.token.parse()?;
    let pool: Address = dep.pool.parse()?;
    let buy_amt = parse_ether(buy_bnb)?;
    let bots: Vec<_> = store.by_role(Role::Swarm).collect();
    println!(
        "Wash swarm: {} wallets x {rounds} round(s), {buy_bnb} tBNB per buy\n",
        bots.len()
    );

    for w in &bots {
        let (provider, me) = wallet_provider(rpc, &w.private_key).await?;
        let gp = gas_price(&provider).await?;
        let erc20 = Erc20::new(token, &provider);
        let p = Pool::new(pool, &provider);

        // one-time max approval so every later sell works
        let pend = erc20.approve(pool, U256::MAX).gas_price(gp).send().await?;
        confirm(&provider, pend).await?;

        for r in 0..rounds {
            let pend = p.buy(U256::ZERO).value(buy_amt).gas_price(gp).send().await?;
            confirm(&provider, pend).await?;
            let bal = erc20.balanceOf(me).call().await?;
            let pend = p.sell(bal, U256::ZERO).gas_price(gp).send().await?;
            confirm(&provider, pend).await?;
            println!(
                "  swarm[{:>2}] {} round {}/{rounds}: bought+sold {} WASH",
                w.index,
                &w.address[..10],
                r + 1,
                alloy::primitives::utils::format_ether(bal)
            );
        }
    }
    println!("\nWash swarm done. Per-wallet buy≈sell — token should now trip the filter.");
    Ok(())
}
