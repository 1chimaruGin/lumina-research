#include "config.hpp"
#include "hex_utils.hpp"

#include <yaml-cpp/yaml.h>
#include <nlohmann/json.hpp>

#include <fstream>
#include <sstream>
#include <stdexcept>
#include <iostream>

using json = nlohmann::json;

namespace snipe {

// ── .env loader ──────────────────────────────────────────────────────────────
static std::unordered_map<std::string, std::string> load_dotenv(const std::string& path) {
    std::unordered_map<std::string, std::string> env;
    std::ifstream f(path);
    if (!f.is_open()) return env;
    std::string line;
    while (std::getline(f, line)) {
        if (line.empty() || line[0] == '#') continue;
        auto eq = line.find('=');
        if (eq == std::string::npos) continue;
        env[line.substr(0, eq)] = line.substr(eq + 1);
    }
    return env;
}

// ── JSON wallet file loader ───────────────────────────────────────────────────
// Expects array of {"address":"0x...","name":"...","groups":[...]}
static std::vector<TrackedWallet> load_wallets_json(const std::string& path) {
    std::ifstream f(path);
    if (!f.is_open())
        throw std::runtime_error("Cannot open wallet file: " + path);
    json arr = json::parse(f);
    std::vector<TrackedWallet> out;
    int rank = 1;
    for (auto& item : arr) {
        TrackedWallet w;
        w.address = hex::lowercase(item.value("address", ""));
        w.name    = item.value("name", "?");
        w.rank    = rank++;
        if (!w.address.empty()) out.push_back(w);
    }
    return out;
}

// ── Helpers ───────────────────────────────────────────────────────────────────
std::string Config::target_name_for(const std::string& addr) const {
    for (const auto& t : targets)
        if (t.address == addr) return t.name;
    return "?";
}

std::string Config::dev_name_for(const std::string& addr) const {
    for (const auto& d : dev_wallets)
        if (d.address == addr) return d.name;
    return "?";
}

int Config::dev_rank_for(const std::string& addr) const {
    for (const auto& d : dev_wallets)
        if (d.address == addr) return d.rank;
    return 0;
}

// ── Config::load ──────────────────────────────────────────────────────────────
Config Config::load(const std::string& yaml_path) {
    Config cfg;

    // 1. Load .env (same directory as yaml, or CWD)
    std::string env_path = ".env";
    {
        auto slash = yaml_path.rfind('/');
        if (slash != std::string::npos)
            env_path = yaml_path.substr(0, slash + 1) + ".env";
    }
    auto env = load_dotenv(env_path);

    // 2. Load YAML
    YAML::Node root;
    try {
        root = YAML::LoadFile(yaml_path);
    } catch (const std::exception& e) {
        throw std::runtime_error("Cannot load " + yaml_path + ": " + e.what());
    }

    // 3. RPC URLs — YAML takes priority; fallback to .env
    //    Endpoint 1 (owl)     → dev_monitor  (TOKEN_CREATE logs, always-on)
    //    Endpoint 2 (uranium) → mempool_listener (newPendingTransactions, on-demand)
    if (auto r = root["rpc"]) {
        cfg.rpc_url   = r["url"].as<std::string>("");
        cfg.wss_url   = r["wss_url"].as<std::string>("");
        cfg.rpc_url_2 = r["url_2"].as<std::string>("");
        cfg.wss_url_2 = r["wss_url_2"].as<std::string>("");
    }
    // Endpoint 1 — required
    if (cfg.rpc_url.empty() && env.count("QUICKNODE_BSC_RPC_URL"))
        cfg.rpc_url = env.at("QUICKNODE_BSC_RPC_URL");
    if (cfg.wss_url.empty() && env.count("QUICKNODE_BSC_WSS_URL"))
        cfg.wss_url = env.at("QUICKNODE_BSC_WSS_URL");
    // Endpoint 2 — optional (falls back to endpoint 1 if absent)
    if (cfg.rpc_url_2.empty() && env.count("QUICKNODE_BSC_RPC_URL_2"))
        cfg.rpc_url_2 = env.at("QUICKNODE_BSC_RPC_URL_2");
    if (cfg.wss_url_2.empty() && env.count("QUICKNODE_BSC_WSS_URL_2"))
        cfg.wss_url_2 = env.at("QUICKNODE_BSC_WSS_URL_2");

    if (cfg.rpc_url.empty()) throw std::runtime_error("RPC URL not set (QUICKNODE_BSC_RPC_URL)");
    if (cfg.wss_url.empty()) throw std::runtime_error("WSS URL not set (QUICKNODE_BSC_WSS_URL)");

    // 4. Contracts
    cfg.proxy_manager = "0x5c952063c7fc8610ffdb798152d69f0b9550762b";
    cfg.aggregator    = "0x1de460f363af910f51726def188f9004276bf4bc";
    if (auto c = root["contracts"]) {
        auto pm = c["proxy_manager"].as<std::string>("");
        auto ag = c["aggregator"].as<std::string>("");
        if (!pm.empty()) cfg.proxy_manager = hex::lowercase(pm);
        if (!ag.empty()) cfg.aggregator    = hex::lowercase(ag);
    }

    // 5. Watch window
    cfg.watch_seconds = root["watch_seconds"].as<uint64_t>(60);

    // 6. KOLs — from JSON file
    std::string kols_file = root["kols_file"].as<std::string>("kols.json");
    cfg.targets = load_wallets_json(kols_file);
    for (const auto& t : cfg.targets)
        cfg.target_address_set.insert(t.address);

    // 7. Magnetic devs — from JSON file
    std::string devs_file = root["devs_file"].as<std::string>("magnetic_devs.json");
    cfg.dev_wallets = load_wallets_json(devs_file);
    for (const auto& d : cfg.dev_wallets)
        cfg.dev_address_set.insert(d.address);

    // 8. Logging
    if (auto l = root["logging"]) {
        cfg.probe_file = l["probe_file"].as<std::string>("probe_hits.csv");
        cfg.timing     = l["timing"].as<bool>(true);
    }

    // 9. Execution — wallet secrets from .env
    if (env.count("PRIVATE_KEY"))        cfg.private_key    = env.at("PRIVATE_KEY");
    if (env.count("OUR_ADDRESS"))        cfg.our_address    = env.at("OUR_ADDRESS");
    if (env.count("PUISSANT_URL"))       cfg.puissant_url   = env.at("PUISSANT_URL");
    if (env.count("BLOCKRAZOR_URL"))     cfg.blockrazor_url = env.at("BLOCKRAZOR_URL");
    if (env.count("BLOCKRAZOR_API_KEY")) cfg.blockrazor_key = env.at("BLOCKRAZOR_API_KEY");

    // 10. Execution parameters from config.yaml
    if (auto ex = root["execution"]) {
        cfg.dry_run              = ex["dry_run"].as<bool>(true);
        cfg.trade_amount_bnb     = ex["trade_amount_bnb"].as<double>(0.04);
        cfg.max_mcap_usd         = ex["max_mcap_usd"].as<double>(6000.0);
        cfg.bnb_price_usd        = ex["bnb_price_usd"].as<double>(600.0);

        cfg.mode                    = ex["mode"].as<std::string>("auto");
        cfg.front_run_max_gas_gwei  = ex["front_run_max_gas_gwei"].as<double>(100.0);
        cfg.fast_copy_gas_gwei      = ex["fast_copy_gas_gwei"].as<double>(60.0);
        cfg.fast_copy_kol_max       = ex["fast_copy_kol_max"].as<double>(200.0);
        cfg.copy_gas_gwei           = ex["copy_gas_gwei"].as<double>(5.0);

        cfg.max_ms_after_create       = ex["max_ms_after_create"].as<uint64_t>(10000);
        cfg.multi_kol_size_multiplier = ex["multi_kol_size_multiplier"].as<double>(2.0);
        cfg.daily_budget_bnb          = ex["daily_budget_bnb"].as<double>(0.3);

        if (ex["kols"] && ex["kols"].IsSequence()) {
            for (const auto& k : ex["kols"])
                cfg.execution_kols.push_back(k.as<std::string>());
        }

        cfg.calldata_template  = ex["calldata_template"].as<std::string>("");
        cfg.calldata_token_word = ex["calldata_token_word"].as<int>(-1);
    }

    // 11. Exit system
    if (auto ex = root["exit"]) {
        cfg.exit.strategy       = ex["strategy"].as<std::string>("progressive_ladder");
        cfg.exit.kol_sell_exit  = ex["kol_sell_exit"].as<bool>(true);
        cfg.exit.sell_gas_limit = ex["sell_gas_limit"].as<uint64_t>(150000);
        cfg.exit.sell_gas_gwei  = ex["sell_gas_gwei"].as<double>(5.0);

        cfg.exit.sell_template    = ex["sell_template"].as<std::string>("");
        cfg.exit.sell_token_word  = ex["sell_token_word"].as<int>(-1);
        cfg.exit.sell_amount_word = ex["sell_amount_word"].as<int>(-1);

        if (auto lad = ex["ladder"]) {
            if (lad["levels"] && lad["levels"].IsSequence()) {
                for (const auto& lv : lad["levels"]) {
                    ExitLadderLevel el;
                    el.trigger_pct = lv["trigger_pct"].as<double>(0.0);
                    el.sell_pct    = lv["sell_pct"].as<double>(0.0);
                    cfg.exit.ladder.levels.push_back(el);
                }
            }
            cfg.exit.ladder.continuation_step_pct = lad["continuation_step_pct"].as<double>(50.0);
            cfg.exit.ladder.continuation_sell_pct = lad["continuation_sell_pct"].as<double>(5.0);
            cfg.exit.ladder.sl_pct                = lad["sl_pct"].as<double>(-40.0);
            cfg.exit.ladder.sl_to_breakeven       = lad["sl_to_breakeven"].as<bool>(true);
            cfg.exit.ladder.sl_to_first_tp        = lad["sl_to_first_tp"].as<bool>(true);
            cfg.exit.ladder.trail_pct             = lad["trail_pct"].as<double>(30.0);
            cfg.exit.ladder.min_sell_value_bnb    = lad["min_sell_value_bnb"].as<double>(0.002);
            cfg.exit.ladder.min_remaining_pct     = lad["min_remaining_pct"].as<double>(3.0);
            cfg.exit.ladder.max_hold_sec          = lad["max_hold_sec"].as<uint64_t>(90);
        }

        if (auto sm = ex["simple"]) {
            cfg.exit.simple.tp_pct = sm["tp_pct"].as<double>(50.0);
            cfg.exit.simple.sl_pct = sm["sl_pct"].as<double>(-40.0);
        }
        if (auto tr = ex["trailing"]) {
            cfg.exit.trailing.trail_pct = tr["trail_pct"].as<double>(30.0);
            cfg.exit.trailing.arm_pct   = tr["arm_pct"].as<double>(20.0);
            cfg.exit.trailing.sl_pct    = tr["sl_pct"].as<double>(-40.0);
        }
        if (auto td = ex["time_decay"]) {
            cfg.exit.time_decay.interval_sec = td["interval_sec"].as<uint64_t>(10);
            cfg.exit.time_decay.sell_pct     = td["sell_pct"].as<double>(10.0);
            cfg.exit.time_decay.sl_pct       = td["sl_pct"].as<double>(-40.0);
        }
    }

    // Default ladder levels if none configured
    if (cfg.exit.ladder.levels.empty()) {
        cfg.exit.ladder.levels.push_back({50.0, 20.0});
        cfg.exit.ladder.levels.push_back({100.0, 20.0});
    }

    // Clamp sl_pct to (-100, 0] — a value <= -100 makes sl_price negative, breaking
    // the sl_price > 0 guard in check_progressive_ladder and silencing the SL entirely.
    auto clamp_sl = [](double& sl) {
        if (sl <= -100.0) { sl = -99.0; }
        if (sl > 0.0)     { sl = -1.0;  }
    };
    clamp_sl(cfg.exit.ladder.sl_pct);
    clamp_sl(cfg.exit.simple.sl_pct);
    clamp_sl(cfg.exit.trailing.sl_pct);
    clamp_sl(cfg.exit.time_decay.sl_pct);

    return cfg;
}

void Config::print() const {
    std::cout << "[CONFIG] WSS1: " << wss_url.substr(0, 50) << "...  (dev_monitor)\n"
              << "[CONFIG] RPC1: " << rpc_url.substr(0, 50) << "...\n";
    if (!wss_url_2.empty())
        std::cout << "[CONFIG] WSS2: " << wss_url_2.substr(0, 50) << "...  (mempool)\n"
                  << "[CONFIG] RPC2: " << rpc_url_2.substr(0, 50) << "...\n";
    else
        std::cout << "[CONFIG] WSS2: (not set — mempool shares endpoint 1)\n";
    std::cout
              << "[CONFIG] Proxy manager: " << proxy_manager << "\n"
              << "[CONFIG] Aggregator:    " << aggregator << "\n"
              << "[CONFIG] Watch window:  " << watch_seconds << "s\n"
              << "[CONFIG] KOLs (" << targets.size() << "):";
    for (const auto& t : targets)
        std::cout << " " << t.name;
    std::cout << "\n[CONFIG] Magnetic devs (" << dev_wallets.size() << "): ranks 1–"
              << dev_wallets.size() << "\n"
              << "[CONFIG] Probe log: " << probe_file << "\n"
              << "[CONFIG] ── Execution ──────────────────────────────────\n"
              << "[CONFIG] Dry run:      " << (dry_run ? "YES (no txs sent)" : "NO — LIVE") << "\n"
              << "[CONFIG] Mode:         " << mode << "\n"
              << "[CONFIG] Trade amount: " << trade_amount_bnb << " BNB\n"
              << "[CONFIG] Max mcap:     $" << max_mcap_usd << " (BNB=$" << bnb_price_usd << ")\n"
              << "[CONFIG] Gas (auto):   front_run≤" << front_run_max_gas_gwei
                                       << "  fast_copy=" << fast_copy_gas_gwei
                                       << "  copy=" << copy_gas_gwei << " gwei\n"
              << "[CONFIG] Decider:      max_ms_after_create=" << max_ms_after_create
                                       << "  multi_kol_x" << multi_kol_size_multiplier
                                       << "  daily=" << daily_budget_bnb << "BNB\n"
              << "[CONFIG] Wallet:       " << (our_address.empty() ? "(not set)" : our_address) << "\n"
              << "[CONFIG] Calldata:     " << (calldata_template.empty() ? "(not set — run decode_calldata.py)" : "OK (token_word=" + std::to_string(calldata_token_word) + ")") << "\n"
              << "[CONFIG] Exec KOLs:   ";
    if (execution_kols.empty()) {
        std::cout << "(none — probe only)";
    } else {
        for (const auto& k : execution_kols) std::cout << " " << k;
    }
    std::cout << "\n"
              << "[CONFIG] ── Exit ────────────────────────────────────────\n"
              << "[CONFIG] Strategy:     " << exit.strategy << "\n"
              << "[CONFIG] Sell gas:     " << exit.sell_gas_gwei << "gwei  limit=" << exit.sell_gas_limit << "\n"
              << "[CONFIG] KOL sell exit:" << (exit.kol_sell_exit ? " yes" : " no") << "\n"
              << "[CONFIG] Sell calldata:" << (exit.sell_ready() ? " OK" : " NOT SET — run decode_calldata.py on a sell tx") << "\n";
    if (exit.strategy == "progressive_ladder") {
        std::cout << "[CONFIG] Ladder levels:";
        for (const auto& lv : exit.ladder.levels)
            std::cout << " +" << lv.trigger_pct << "%→sell" << lv.sell_pct << "%";
        std::cout << "  then every +" << exit.ladder.continuation_step_pct
                  << "%→sell" << exit.ladder.continuation_sell_pct << "%\n"
                  << "[CONFIG] SL/TP:        initial=" << exit.ladder.sl_pct << "%"
                  << "  trail=" << exit.ladder.trail_pct << "%"
                  << "  max_hold=" << exit.ladder.max_hold_sec << "s\n";
    }
}

}  // namespace snipe
