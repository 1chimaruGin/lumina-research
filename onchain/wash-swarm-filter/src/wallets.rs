//! Wallet store: generate, persist, and load the swarm + trader wallets.
//!
//! Everything here is TESTNET-ONLY. Keys are written in plaintext to
//! `wallets.json` on purpose so the harness is reproducible; never point
//! this at mainnet or fund these keys with real value.

use alloy::signers::local::PrivateKeySigner;
use eyre::{Context, Result};
use serde::{Deserialize, Serialize};
use std::path::Path;

/// What a wallet is used for in the simulation.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum Role {
    /// One of the wash-trading swarm bots.
    Swarm,
    /// Wallet A — the honest trader we want to protect with the filter.
    Trader,
    /// Funder / token deployer that bankrolls the rest from a faucet.
    Master,
    /// Decoy / sybil wallet — appears as an organic-looking imbalanced
    /// trader to dilute the wash_ratio denominator (A3).
    Sybil,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Wallet {
    pub index: u32,
    pub role: Role,
    pub address: String,
    /// 0x-prefixed 32-byte secp256k1 private key. Testnet only.
    pub private_key: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct WalletStore {
    pub network: String,
    pub chain_id: u64,
    pub wallets: Vec<Wallet>,
}

impl WalletStore {
    pub fn load(path: impl AsRef<Path>) -> Result<Self> {
        let raw = std::fs::read_to_string(path.as_ref())
            .with_context(|| format!("reading {}", path.as_ref().display()))?;
        serde_json::from_str(&raw).context("parsing wallet store")
    }

    pub fn save(&self, path: impl AsRef<Path>) -> Result<()> {
        let json = serde_json::to_string_pretty(self)?;
        std::fs::write(path.as_ref(), json)
            .with_context(|| format!("writing {}", path.as_ref().display()))?;
        Ok(())
    }

    pub fn by_role(&self, role: Role) -> impl Iterator<Item = &Wallet> {
        self.wallets.iter().filter(move |w| w.role == role)
    }
}

/// Append `count` sybil wallets to an existing store (idempotent indexes).
pub fn append_sybils(store: &mut WalletStore, count: u32) {
    let mut next_idx = store.wallets.iter().map(|w| w.index).max().unwrap_or(0) + 1;
    for _ in 0..count {
        let signer = PrivateKeySigner::random();
        let pk = signer.to_bytes();
        store.wallets.push(Wallet {
            index: next_idx,
            role: Role::Sybil,
            address: signer.address().to_string(),
            private_key: format!("0x{}", alloy::hex::encode(pk)),
        });
        next_idx += 1;
    }
}

/// Build a fresh store: 1 master + 1 trader (Wallet A) + `swarm_count` swarm bots.
pub fn generate(swarm_count: u32) -> WalletStore {
    let mut wallets = Vec::new();
    let mut idx = 0u32;

    let push = |role: Role, idx: &mut u32, wallets: &mut Vec<Wallet>| {
        let signer = PrivateKeySigner::random();
        let pk = signer.to_bytes(); // FieldBytes (32 bytes)
        wallets.push(Wallet {
            index: *idx,
            role,
            address: signer.address().to_string(),
            private_key: format!("0x{}", alloy::hex::encode(pk)),
        });
        *idx += 1;
    };

    push(Role::Master, &mut idx, &mut wallets);
    push(Role::Trader, &mut idx, &mut wallets);
    for _ in 0..swarm_count {
        push(Role::Swarm, &mut idx, &mut wallets);
    }

    WalletStore {
        network: "bsc-testnet".to_string(),
        chain_id: 97,
        wallets,
    }
}
