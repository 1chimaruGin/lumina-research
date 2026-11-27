//! Detectors. Each consumes the same fetched `Transfer` events and
//! returns a `Verdict`. New defenses plug in as new functions.
//!
//! D0  wash_ratio    — port of C++ token_registry.cpp:149-218
//!                     |buy-sell|/max <= 2% per wallet; veto > 20%
//! D1  coord_cluster — first-touch block clustering (>=K wallets in W blocks)
//! D2  p2p_ring      — non-pool token transfers => buy-bot ↔ sell-bot ring
//! D3  burst         — trade-density per block

use alloy::primitives::{Address, U256};
use alloy::providers::{Provider, ProviderBuilder};
use alloy::rpc::types::Filter;
use alloy::sol;
use alloy::sol_types::SolEvent;
use eyre::Result;
use std::collections::{HashMap, HashSet};

sol! {
    event Transfer(address indexed from, address indexed to, uint256 value);
}

// ---- D0 thresholds (match C++ exactly) ----
pub const WASH_BALANCE_TOL: f64 = 0.02;
pub const WASH_RATIO_VETO: f64 = 0.20;
// ---- D1 thresholds ----
//
// 500 blocks ≈ 25 min on BSC testnet (3s blocks) or ≈ 6 min on mainnet
// (0.75s). Wide enough that a sequential bench harness still trips it;
// in real four.meme deployments coordinated bots fire in ~tens of blocks
// so a tighter W would also work. Tune per chain block-time.
pub const COORD_WINDOW_BLOCKS: u64 = 500;
pub const COORD_MIN_CLUSTER: u32 = 5;
// ---- D2 thresholds ----
pub const RING_MIN_P2P_EDGES: u32 = 3;
// ---- D3 thresholds ----
pub const BURST_MIN_TRADES_PER_BLOCK: u32 = 5;

#[derive(Debug, Clone)]
pub struct TransferEvent {
    pub from: Address,
    pub to: Address,
    pub value: u128,
    pub block: u64,
}

pub struct Verdict {
    pub detector: &'static str,
    pub hard_reject: bool,
    pub summary: String,
}

pub fn print_verdict(v: &Verdict) {
    let tag = if v.hard_reject { "HARD_REJECT" } else { "OK" };
    println!("  [{:<13}] {tag:<11}  {}", v.detector, v.summary);
}

/// Fetch every `Transfer(from,to,value)` for `token` in [from_block, to_block].
pub async fn fetch_transfers(
    rpc: &str,
    token: Address,
    from_block: u64,
    to_block: u64,
) -> Result<Vec<TransferEvent>> {
    let provider = ProviderBuilder::new().connect(rpc).await?;
    let mut out = Vec::new();
    let mut from = from_block;
    while from <= to_block {
        let to = (from + 900).min(to_block);
        let f = Filter::new()
            .address(token)
            .event_signature(Transfer::SIGNATURE_HASH)
            .from_block(from)
            .to_block(to);
        for log in provider.get_logs(&f).await? {
            let ev = Transfer::decode_log(&log.inner)?;
            let v: u128 = U256::from(ev.value).try_into().unwrap_or(u128::MAX);
            out.push(TransferEvent {
                from: ev.from,
                to: ev.to,
                value: v,
                block: log.block_number.unwrap_or_default(),
            });
        }
        from = to + 1;
    }
    Ok(out)
}

// =================================================================
// D0  wash_ratio — port of C++ token_registry.cpp:149-218
// =================================================================
pub fn wash_ratio(events: &[TransferEvent], ignore: &[Address]) -> Verdict {
    #[derive(Default, Clone, Copy)]
    struct F {
        buy: u128,
        sell: u128,
    }
    let ig: HashSet<Address> = ignore.iter().copied().collect();
    let mut flows: HashMap<Address, F> = HashMap::new();
    for e in events {
        flows.entry(e.from).or_default().sell += e.value;
        flows.entry(e.to).or_default().buy += e.value;
    }
    let (mut active, mut wash) = (0u32, 0u32);
    for (addr, fl) in &flows {
        if ig.contains(addr) || fl.buy == 0 || fl.sell == 0 {
            continue;
        }
        active += 1;
        let (b, s) = (fl.buy as f64, fl.sell as f64);
        if (b - s).abs() / b.max(s) <= WASH_BALANCE_TOL {
            wash += 1;
        }
    }
    let ratio = if active > 0 { wash as f64 / active as f64 } else { 0.0 };
    Verdict {
        detector: "wash_ratio",
        hard_reject: ratio > WASH_RATIO_VETO,
        summary: format!(
            "active={active} wash-like={wash} ratio={ratio:.3} (veto>{WASH_RATIO_VETO:.2})"
        ),
    }
}

// =================================================================
// D1  coord_cluster — first-touch block clustering
//   K+ wallets that first interact with the token within W blocks
//   of each other = coordinated swarm.
// =================================================================
pub fn coord_cluster(events: &[TransferEvent], ignore: &[Address]) -> Verdict {
    let ig: HashSet<Address> = ignore.iter().copied().collect();
    let mut first_touch: HashMap<Address, u64> = HashMap::new();
    for e in events {
        for a in [e.from, e.to] {
            if !ig.contains(&a) {
                first_touch.entry(a).and_modify(|b| *b = (*b).min(e.block)).or_insert(e.block);
            }
        }
    }
    let mut blocks: Vec<u64> = first_touch.values().copied().collect();
    blocks.sort_unstable();
    // sliding window: max #addresses with first-touch in any W-block window
    let mut max_cluster = 0u32;
    let mut win_start_block = 0u64;
    let mut l = 0usize;
    for r in 0..blocks.len() {
        while blocks[r] - blocks[l] > COORD_WINDOW_BLOCKS {
            l += 1;
        }
        let size = (r - l + 1) as u32;
        if size > max_cluster {
            max_cluster = size;
            win_start_block = blocks[l];
        }
    }
    Verdict {
        detector: "coord_cluster",
        hard_reject: max_cluster >= COORD_MIN_CLUSTER,
        summary: format!(
            "max_cluster={max_cluster} in W={COORD_WINDOW_BLOCKS} blocks (from {win_start_block}); threshold>={COORD_MIN_CLUSTER}"
        ),
    }
}

// =================================================================
// D2  p2p_ring — non-pool token transfers reveal a ring topology.
//   In honest trading every Transfer touches the pool. Wallet→wallet
//   transfers (excluding pool/zero) are the signature of a buy-bot
//   relaying tokens to a sell-bot.
// =================================================================
pub fn p2p_ring(events: &[TransferEvent], ignore: &[Address]) -> Verdict {
    let ig: HashSet<Address> = ignore.iter().copied().collect();
    let mut edges = 0u32;
    let mut nodes: HashSet<Address> = HashSet::new();
    for e in events {
        if ig.contains(&e.from) || ig.contains(&e.to) {
            continue;
        }
        if e.from == Address::ZERO || e.to == Address::ZERO {
            continue;
        }
        edges += 1;
        nodes.insert(e.from);
        nodes.insert(e.to);
    }
    Verdict {
        detector: "p2p_ring",
        hard_reject: edges >= RING_MIN_P2P_EDGES,
        summary: format!(
            "non-pool transfers={edges} across {} wallets (threshold>={RING_MIN_P2P_EDGES})",
            nodes.len()
        ),
    }
}

// =================================================================
// D3  burst — temporal density (trades per block).
// =================================================================
pub fn burst(events: &[TransferEvent], ignore: &[Address]) -> Verdict {
    let ig: HashSet<Address> = ignore.iter().copied().collect();
    let mut per_block: HashMap<u64, u32> = HashMap::new();
    for e in events {
        if ig.contains(&e.from) && ig.contains(&e.to) {
            continue;
        }
        *per_block.entry(e.block).or_insert(0) += 1;
    }
    let (peak_block, peak) = per_block
        .iter()
        .max_by_key(|(_, v)| **v)
        .map(|(b, v)| (*b, *v))
        .unwrap_or((0, 0));
    Verdict {
        detector: "burst",
        hard_reject: peak >= BURST_MIN_TRADES_PER_BLOCK,
        summary: format!(
            "peak={peak} trades in block {peak_block} (threshold>={BURST_MIN_TRADES_PER_BLOCK})"
        ),
    }
}

// Backwards-compat shim for trader.rs and the old `filter` subcommand:
// runs D0 over a recent block window. The new `analyze` command uses
// explicit ranges from the attack log.
pub async fn analyze_lookback(
    rpc: &str,
    token: Address,
    ignore: &[Address],
    lookback: u64,
) -> Result<Verdict> {
    let provider = ProviderBuilder::new().connect(rpc).await?;
    let head = provider.get_block_number().await?;
    let start = head.saturating_sub(lookback);
    let events = fetch_transfers(rpc, token, start, head).await?;
    Ok(wash_ratio(&events, ignore))
}
