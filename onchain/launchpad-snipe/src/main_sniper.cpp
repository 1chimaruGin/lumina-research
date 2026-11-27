/*
 * launchpad-snipe — four.meme KOL Front-Run Sniper
 *
 * Detection:
 *   PENDING — eth_subscribe(newPendingTransactions, true) via WSS
 *             Full tx objects, zero-latency in-memory filter.
 *             Only connected during active 15s watch windows (saves credits).
 *
 * Three execution modes (set in config.yaml → execution.mode):
 *   FRONT_RUN   KOL gas ≤ front_run_max → our gas = KOL+2, submit to all providers
 *   FAST_COPY   KOL gas ≤ fast_copy_kol_max → our gas = fast_copy_gas_gwei
 *   COPY        any gas → our gas = copy_gas_gwei, QuickNode only
 *   auto        degrade through FRONT_RUN → FAST_COPY → COPY based on KOL gas
 *
 * Decider gates (in order):
 *   1. KOL in execution_kols list
 *   2. Direction == BUY
 *   3. ms_after_create ≤ max_ms_after_create
 *   4. Not already in position on this token
 *   5. Daily budget not exhausted
 *   6. Bonding curve mcap < max_mcap_usd (RPC eth_call, 500ms timeout)
 *   Boost: 2+ KOLs on same token → size × multi_kol_size_multiplier
 *
 * Usage:
 *   ./probe                    # uses ./config.yaml
 *   ./probe /path/to/config.yaml
 */

#include "config.hpp"
#include "types.hpp"
#include "hex_utils.hpp"
#include "token_registry.hpp"
#include "dev_monitor.hpp"
#include "mempool_listener.hpp"
#include "decision.hpp"
#include "position_manager.hpp"
#include "tx_signer.hpp"
#include "calldata_builder.hpp"
#include "nonce_manager.hpp"
#include "submitter.hpp"
#include "price_tracker.hpp"
#include "sell_engine.hpp"
#include "exit_manager.hpp"

#include <iostream>
#include <iomanip>
#include <fstream>
#include <mutex>
#include <csignal>
#include <atomic>
#include <thread>
#include <chrono>
#include <memory>

using namespace snipe;

// ─── Globals ─────────────────────────────────────────────
static std::atomic<uint64_t> g_signals_seen{0};
static std::mutex             g_csv_mtx;
static std::atomic<bool>      g_shutdown{false};

// ─── Helpers ─────────────────────────────────────────────
static uint64_t now_ms() {
    return static_cast<uint64_t>(
        std::chrono::duration_cast<std::chrono::milliseconds>(
            std::chrono::system_clock::now().time_since_epoch()
        ).count()
    );
}

static double hex_to_gwei(const std::string& hex_wei) {
    try { return static_cast<double>(std::stoull(hex_wei, nullptr, 16)) / 1e9; }
    catch (...) { return 0.0; }
}

static double hex_to_bnb(const std::string& hex_wei) {
    try { return static_cast<double>(std::stoull(hex_wei, nullptr, 16)) / 1e18; }
    catch (...) { return 0.0; }
}

// ─── CSV Logging ─────────────────────────────────────────
static void log_probe_csv(const std::string& path,
                          const PendingTx& ptx,
                          const std::string& token,
                          const TokenEntry& entry,
                          uint64_t ms_after_create,
                          const std::string& kol_name) {
    std::lock_guard<std::mutex> lock(g_csv_mtx);
    bool new_file = !std::ifstream(path).good();
    std::ofstream f(path, std::ios::app);
    if (new_file) {
        f << "timestamp_ms,ms_after_create,direction,kol_name,kol_address,"
          << "token_address,dev_name,dev_rank,tx_hash,gas_gwei,value_bnb\n";
    }
    f << now_ms()                    << ","
      << ms_after_create             << ","
      << ptx.direction               << ","
      << kol_name                    << ","
      << ptx.from                    << ","
      << token                       << ","
      << entry.dev_name              << ","
      << entry.dev_rank              << ","
      << ptx.hash                    << ","
      << std::fixed << std::setprecision(2) << hex_to_gwei(ptx.gas_price) << ","
      << std::setprecision(6)        << hex_to_bnb(ptx.value) << "\n";
}

// ─── Signal Handler ──────────────────────────────────────
static void signal_handler(int) { g_shutdown.store(true); }

// ─── Main ───────────────────────────────────────────────
int main(int argc, char* argv[]) {
    std::cout <<
        "╔══════════════════════════════════════════════════════╗\n"
        "║  launchpad-snipe — KOL Front-Run Sniper              ║\n"
        "║  TOKEN_CREATE → watch window → detect KOL swap()     ║\n"
        "╚══════════════════════════════════════════════════════╝\n\n";

    std::string config_path = "config.yaml";
    if (argc > 1) config_path = argv[1];

    Config cfg;
    try {
        cfg = Config::load(config_path);
    } catch (const std::exception& e) {
        std::cerr << "[FATAL] " << e.what() << "\n";
        return 1;
    }
    cfg.print();
    std::cout << "\n";

    // ── Validate execution readiness ─────────────────────────
    bool exec_ready = true;
    if (!cfg.dry_run) {
        if (cfg.private_key.empty()) {
            std::cerr << "[WARN] PRIVATE_KEY not set — execution disabled\n";
            exec_ready = false;
        }
        if (cfg.calldata_template.empty() || cfg.calldata_token_word < 0) {
            std::cerr << "[WARN] calldata_template not set — run tools/decode_calldata.py first\n";
            exec_ready = false;
        }
    }
    bool execution_enabled = !cfg.dry_run && exec_ready && !cfg.execution_kols.empty();

    // ── Execution components (only initialise if needed) ─────
    std::unique_ptr<TxSigner>        signer;
    std::unique_ptr<CalldataBuilder> builder;
    std::unique_ptr<NonceManager>    nonces;
    std::unique_ptr<Submitter>       sub;

    if (execution_enabled || !cfg.execution_kols.empty()) {
        if (!cfg.private_key.empty()) {
            try {
                signer = std::make_unique<TxSigner>(cfg.private_key);
                std::cout << "[EXEC] Wallet: " << signer->address() << "\n";
            } catch (const std::exception& e) {
                std::cerr << "[WARN] TxSigner init failed: " << e.what() << "\n";
            }
        }

        if (!cfg.calldata_template.empty() && cfg.calldata_token_word >= 0) {
            try {
                builder = std::make_unique<CalldataBuilder>(cfg.calldata_template,
                                                             cfg.calldata_token_word);
                std::cout << "[EXEC] Calldata builder ready\n";
            } catch (const std::exception& e) {
                std::cerr << "[WARN] CalldataBuilder init failed: " << e.what() << "\n";
            }
        }

        if (execution_enabled && signer) {
            nonces = std::make_unique<NonceManager>();
            try {
                nonces->init(cfg.rpc_url, signer->address());
                std::cout << "[EXEC] Nonce: " << nonces->current() << "\n";
            } catch (const std::exception& e) {
                std::cerr << "[WARN] NonceManager init failed: " << e.what() << "\n";
                execution_enabled = false;
            }

            sub = std::make_unique<Submitter>(cfg.rpc_url, cfg.puissant_url,
                                              cfg.blockrazor_url, cfg.blockrazor_key);
        }

        // Sell template (optional — exit sells only possible when this is set)
        if (!cfg.exit.sell_ready()) {
            std::cout << "[EXEC] No sell template — run decode_calldata.py on a sell tx\n"
                      << "[EXEC] Exit system active in price-tracking mode only\n";
        } else if (builder) {
            try {
                builder->set_sell_template(cfg.exit.sell_template,
                                            cfg.exit.sell_token_word,
                                            cfg.exit.sell_amount_word);
                std::cout << "[EXEC] Sell calldata builder ready\n";
            } catch (const std::exception& e) {
                std::cerr << "[WARN] Sell template init failed: " << e.what() << "\n";
            }
        }
    }

    PositionManager positions;
    DecisionEngine  engine(cfg, positions, cfg.rpc_url);

    // ── Exit system (sell_engine + exit_manager + price_tracker) ────────────
    std::unique_ptr<SellEngine>  sell_engine;
    std::unique_ptr<ExitManager> exit_manager;

    if (execution_enabled && signer && sub && builder) {
        sell_engine  = std::make_unique<SellEngine>(cfg, *builder, *signer, *nonces, *sub);
        exit_manager = std::make_unique<ExitManager>(cfg, positions, *sell_engine);
        std::cout << "[EXEC] Exit system: strategy=" << cfg.exit.strategy
                  << (cfg.exit.sell_ready() ? "  sells=READY" : "  sells=PENDING (need sell template)")
                  << "\n";
    }

    TokenRegistry registry;

    std::signal(SIGINT,  signal_handler);
    std::signal(SIGTERM, signal_handler);

    // ── Thread 1: Dev Monitor ─────────────────────────────────
    DevMonitor dev_monitor(cfg, registry);
    std::thread dev_thread([&dev_monitor]() { dev_monitor.run(); });
    std::cout << "[MAIN] Dev monitor started\n";

    // ── Thread 2: TTL expiry (wall-clock, every 5s) ───────────
    std::thread ttl_thread([&registry, &cfg]() {
        uint64_t watch_ms = cfg.watch_seconds * 1000ULL;
        while (!g_shutdown.load()) {
            std::this_thread::sleep_for(std::chrono::seconds(5));
            registry.expire_old(watch_ms);
        }
    });
    std::cout << "[MAIN] TTL manager started — expiring tokens after "
              << cfg.watch_seconds << "s\n";

    // ── Thread 3: Mempool Listener ────────────────────────────
    MempoolListener mempool(cfg, registry,
        [&](const PendingTx& ptx, const std::string& token, const TokenEntry& entry) {
            uint64_t seen     = now_ms();
            uint64_t ms_after = (seen > entry.create_time_ms)
                              ? (seen - entry.create_time_ms) : 0;

            std::string kol_name = cfg.target_name_for(ptx.from);
            double gas_gwei  = hex_to_gwei(ptx.gas_price);
            double value_bnb = hex_to_bnb(ptx.value);

            std::cout << "\n[PENDING HIT]"
                      << "  " << ptx.direction
                      << "  kol="     << kol_name
                      << "  token="   << token.substr(0, 12) << "..."
                      << "  dev="     << entry.dev_name << "(#" << entry.dev_rank << ")"
                      << "  ms_after_create=" << ms_after
                      << "  gas="     << std::fixed << std::setprecision(1) << gas_gwei << "gwei"
                      << "  value="   << std::setprecision(4) << value_bnb << "BNB"
                      << "  tx="      << ptx.hash.substr(0, 12) << "...\n";

            log_probe_csv(cfg.probe_file, ptx, token, entry, ms_after, kol_name);
            g_signals_seen.fetch_add(1);

            positions.record_kol_hit(token, kol_name);
            positions.reset_daily_if_new_day();

            if (cfg.execution_kols.empty()) return;

            auto dec = engine.evaluate(ptx, token, entry, ms_after);
            if (dec.action == Decision::Action::SKIP) {
                std::cout << "[SKIP] " << dec.reason << "\n";
                return;
            }

            if (cfg.dry_run || !signer || !builder) {
                std::cout << "[DRY RUN] mode=" << mode_str(dec.mode)
                          << "  gas=" << dec.gas_gwei << "gwei"
                          << "  size=" << dec.size_bnb << "BNB"
                          << "  token=" << token.substr(0, 12) << "...\n";
                return;
            }

            std::string calldata;
            try {
                calldata = builder->build_buy(token);
            } catch (const std::exception& e) {
                std::cerr << "[ERROR] build_buy: " << e.what() << "\n";
                return;
            }

            uint64_t nonce   = nonces->next();
            uint64_t gas_wei = static_cast<uint64_t>(dec.gas_gwei * 1e9);
            uint64_t val_wei = static_cast<uint64_t>(dec.size_bnb * 1e18);

            std::string raw_tx;
            try {
                raw_tx = signer->sign_tx(nonce, gas_wei, 300000,
                                          cfg.aggregator, val_wei, calldata);
            } catch (const std::exception& e) {
                std::cerr << "[ERROR] sign_tx: " << e.what() << "\n";
                return;
            }

            auto result = sub->send(raw_tx, dec.mode);

            if (result.success) {
                std::cout << "[TRADE] " << mode_str(dec.mode)
                          << "  gas=" << dec.gas_gwei << "gwei"
                          << "  size=" << dec.size_bnb << "BNB"
                          << "  provider=" << result.provider
                          << "  hash=" << result.tx_hash.substr(0, 14) << "...\n";
                positions.open({token, mode_str(dec.mode), result.tx_hash,
                                dec.size_bnb, dec.gas_gwei, now_ms()});
                if (exit_manager) exit_manager->on_buy(token, mode_str(dec.mode));
            } else {
                std::cerr << "[ERROR] submit failed via " << result.provider
                          << ": " << result.error << "\n";
            }
        }
    );

    std::thread mempool_thread([&mempool]() { mempool.run(); });
    std::cout << "[MAIN] Mempool listener started\n";

    // ── Thread 4: Price Tracker (WSS1 slot 2 — TOKEN_PURCHASE/SALE logs) ─────
    std::unique_ptr<PriceTracker> price_tracker;
    std::thread price_thread;
    std::thread exit_thread;

    if (exit_manager) {
        price_tracker = std::make_unique<PriceTracker>(cfg,
            [&exit_manager](const std::string& token, double price_bnb,
                             double tokens_amount, double bnb_amount,
                             bool is_sell, const std::string& actor) {
                exit_manager->on_price(token, price_bnb, tokens_amount,
                                        bnb_amount, is_sell, actor);
            });
        price_thread = std::thread([&price_tracker]() { price_tracker->run(); });
        std::cout << "[MAIN] Price tracker started\n";

        // ── Thread 5: Exit Manager (tick loop + sell queue) ───────────────────
        exit_thread = std::thread([&exit_manager]() { exit_manager->run(); });
        std::cout << "[MAIN] Exit manager started (strategy=" << cfg.exit.strategy << ")\n";
    }

    std::cout << "\n[MAIN] Probe active — press Ctrl+C to stop\n"
              << "[MAIN] Watching " << cfg.dev_wallets.size() << " magnetic dev(s), "
              << cfg.targets.size() << " KOL(s)\n"
              << "[MAIN] Logging hits to: " << cfg.probe_file << "\n";
    if (!cfg.execution_kols.empty()) {
        std::cout << "[MAIN] Execution: " << (cfg.dry_run ? "DRY RUN" : "LIVE")
                  << "  mode=" << cfg.mode << "  kols:";
        for (const auto& k : cfg.execution_kols) std::cout << " " << k;
        std::cout << "\n";
    }
    std::cout << "\n";

    auto start_time  = std::chrono::steady_clock::now();
    auto last_hb     = start_time;

    while (!g_shutdown.load()) {
        std::this_thread::sleep_for(std::chrono::milliseconds(200));

        auto now = std::chrono::steady_clock::now();
        if (now - last_hb >= std::chrono::seconds(30)) {
            last_hb = now;
            uint64_t uptime_s = std::chrono::duration_cast<std::chrono::seconds>(
                now - start_time).count();
            std::cout << "[ALIVE] uptime=" << uptime_s / 60 << "m" << uptime_s % 60 << "s"
                      << "  watching=" << registry.watching_count() << " token(s)"
                      << "  hits=" << g_signals_seen.load() << "\n";
        }
    }

    std::cout << "\n[MAIN] Shutting down...\n";
    dev_monitor.stop();
    mempool.stop();
    if (price_tracker) price_tracker->stop();
    if (exit_manager)  exit_manager->stop();

    if (dev_thread.joinable())     dev_thread.join();
    if (ttl_thread.joinable())     ttl_thread.join();
    if (mempool_thread.joinable()) mempool_thread.join();
    if (price_thread.joinable())   price_thread.join();
    if (exit_thread.joinable())    exit_thread.join();

    std::cout << "[STATS] Probe hits: " << g_signals_seen.load() << "\n"
              << "[STATS] Tokens watched at shutdown: "
              << registry.watching_count() << "\n"
              << "[STATS] Daily spent: " << positions.daily_spent_bnb() << " BNB\n";

    return 0;
}
