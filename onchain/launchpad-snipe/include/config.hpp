#pragma once

#include <string>
#include <vector>
#include <unordered_set>
#include <unordered_map>
#include <cstdint>

namespace snipe {

// ── Exit system config ────────────────────────────────────────────────────────

struct ExitLadderLevel {
    double trigger_pct = 0.0;   // % above entry price to trigger
    double sell_pct    = 0.0;   // % of ORIGINAL token balance to sell
};

struct ExitConfig {
    std::string strategy = "progressive_ladder";  // simple | trailing | progressive_ladder | time_decay

    // ── progressive_ladder ───────────────────────────────────────────────────
    struct {
        std::vector<ExitLadderLevel> levels;     // e.g. {50,20}, {100,20}
        double continuation_step_pct  = 50.0;   // +50% per continuation level
        double continuation_sell_pct  = 5.0;    // 5% of original per continuation
        double sl_pct                 = -40.0;  // initial hard stop-loss
        bool   sl_to_breakeven        = true;   // after level 1: SL → entry
        bool   sl_to_first_tp         = true;   // after level 2: SL → +50% locked
        double trail_pct              = 30.0;   // trailing stop % below peak (armed after level 2)
        double min_sell_value_bnb     = 0.002;  // skip sell if BNB proceeds < this
        double min_remaining_pct      = 3.0;    // close all if < 3% of original remains
        uint64_t max_hold_sec         = 90;     // hard time-out: exit all after this
    } ladder;

    // ── simple ───────────────────────────────────────────────────────────────
    struct {
        double tp_pct = 50.0;
        double sl_pct = -40.0;
    } simple;

    // ── trailing ─────────────────────────────────────────────────────────────
    struct {
        double trail_pct = 30.0;
        double arm_pct   = 20.0;  // arm trailing stop after +20%
        double sl_pct    = -40.0; // hard SL before trailing arms
    } trailing;

    // ── time_decay ───────────────────────────────────────────────────────────
    struct {
        uint64_t interval_sec = 10;   // sell every N seconds
        double   sell_pct     = 10.0; // % of original per sell
        double   sl_pct       = -40.0;
    } time_decay;

    // ── Shared ───────────────────────────────────────────────────────────────
    bool     kol_sell_exit   = true;    // exit immediately when KOL sells
    uint64_t sell_gas_limit  = 150000;
    double   sell_gas_gwei   = 5.0;     // gas for exit sells (always minimum)

    // Sell calldata template — populated by tools/decode_calldata.py on a real sell tx
    std::string sell_template;
    int         sell_token_word  = -1;  // word index of token address in sell calldata
    int         sell_amount_word = -1;  // word index of token amount in sell calldata

    bool sell_ready() const {
        return !sell_template.empty() && sell_token_word >= 0 && sell_amount_word >= 0;
    }
};

// ── Wallet config ─────────────────────────────────────────────────────────────

struct TrackedWallet {
    std::string address;   // lowercase hex with 0x prefix
    std::string name;
    int         rank = 0;  // 1-based rank (devs: from magnetic_devs.json order)
};

struct Config {
    // RPC — endpoint 1 (dev_monitor: TOKEN_CREATE log subscription)
    std::string rpc_url;
    std::string wss_url;

    // RPC — endpoint 2 (mempool_listener: newPendingTransactions, on-demand)
    std::string rpc_url_2;
    std::string wss_url_2;

    // KOLs to watch in mempool (from kols.json)
    std::vector<TrackedWallet> targets;
    std::unordered_set<std::string> target_address_set;

    // Magnetic dev wallets to watch for token creation (from magnetic_devs.json)
    std::vector<TrackedWallet> dev_wallets;
    std::unordered_set<std::string> dev_address_set;

    // Contracts
    std::string proxy_manager;   // PROXY_MANAGER — emits TOKEN_CREATE logs
    std::string aggregator;      // 0x1de460f3... — KOLs send swap() here

    // Watch window after token creation
    uint64_t watch_seconds = 15;

    // Logging
    std::string probe_file = "probe_hits.csv";
    bool timing = true;

    // Execution — wallet (from .env)
    std::string private_key;
    std::string our_address;
    std::string puissant_url;
    std::string blockrazor_url;
    std::string blockrazor_key;

    // Execution — trade params (from config.yaml)
    bool        dry_run              = true;
    double      trade_amount_bnb     = 0.04;
    double      max_mcap_usd         = 6000.0;
    double      bnb_price_usd        = 600.0;
    std::vector<std::string> execution_kols;

    // Execution — mode & gas (from config.yaml)
    std::string mode                 = "auto";  // auto | front_run | fast_copy | copy
    double      front_run_max_gas_gwei  = 100.0;
    double      fast_copy_gas_gwei      = 60.0;
    double      fast_copy_kol_max       = 200.0;
    double      copy_gas_gwei           = 5.0;

    // Execution — decider (from config.yaml)
    uint64_t    max_ms_after_create     = 10000;
    double      multi_kol_size_multiplier = 2.0;
    double      daily_budget_bnb          = 0.3;

    // Execution — calldata template (from config.yaml, populated by decode_calldata.py)
    std::string calldata_template;    // full hex calldata from a real KOL tx
    int         calldata_token_word   = -1;  // word index of token address slot

    // Legacy field — kept for backward compat but unused (max_gas_gwei → front_run_max_gas_gwei)
    double      max_gas_gwei          = 100.0;

    // Exit system
    ExitConfig  exit;

    // Helpers
    bool is_target(const std::string& addr) const { return target_address_set.count(addr) > 0; }
    bool is_dev(const std::string& addr) const { return dev_address_set.count(addr) > 0; }

    std::string target_name_for(const std::string& addr) const;
    std::string dev_name_for(const std::string& addr) const;
    int         dev_rank_for(const std::string& addr) const;

    static Config load(const std::string& yaml_path);
    void print() const;
};

}  // namespace snipe
