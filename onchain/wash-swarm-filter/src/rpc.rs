//! Minimal BSC-testnet connectivity: confirm the chain and read balances.

use alloy::primitives::{utils::format_ether, Address};
use alloy::providers::{Provider, ProviderBuilder};
use eyre::{eyre, Result};

/// Public BSC testnet RPC (chainId 97).
pub const DEFAULT_RPC: &str = "https://bsc-testnet-rpc.publicnode.com";
pub const EXPECTED_CHAIN_ID: u64 = 97;

pub struct Chain {
    provider: alloy::providers::RootProvider,
}

impl Chain {
    /// Connect and assert we are really on BSC testnet.
    pub async fn connect(rpc: &str) -> Result<Self> {
        let provider = ProviderBuilder::new()
            .connect(rpc)
            .await
            .map_err(|e| eyre!("connecting to {rpc}: {e}"))?
            .root()
            .clone();

        let chain_id = provider.get_chain_id().await?;
        if chain_id != EXPECTED_CHAIN_ID {
            return Err(eyre!(
                "refusing to run: connected chainId is {chain_id}, expected {EXPECTED_CHAIN_ID} (BSC testnet). \
                 This harness is testnet-only."
            ));
        }
        Ok(Self { provider })
    }

    pub async fn block_number(&self) -> Result<u64> {
        Ok(self.provider.get_block_number().await?)
    }

    /// Balance in BNB as a human string, plus raw wei.
    pub async fn balance(&self, addr: &str) -> Result<(String, u128)> {
        let a: Address = addr.parse().map_err(|e| eyre!("bad address {addr}: {e}"))?;
        let wei = self.provider.get_balance(a).await?;
        Ok((format_ether(wei), wei.try_into().unwrap_or(u128::MAX)))
    }
}
