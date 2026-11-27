/*
 * probe — KOL swap detector, monitoring only, no execution.
 *
 * Detection:
 *   PENDING — eth_subscribe(newPendingTransactions, true) via WSS
 *             Full tx objects, zero-latency in-memory filter.
 *             On-demand: only connected during active 15s watch windows.
 *
 * Usage:
 *   ./probe                      # uses ./config.yaml
 *   ./probe /path/to/config.yaml
 */

#include "config.hpp"
#include "types.hpp"
#include "hex_utils.hpp"
#include "token_registry.hpp"
#include "dev_monitor.hpp"
#include "mempool_listener.hpp"

#include <iostream>
#include <iomanip>
#include <fstream>
#include <sstream>
#include <mutex>
#include <csignal>
#include <atomic>
#include <thread>
#include <chrono>

using namespace snipe;

static std::atomic<uint64_t> g_hits{0};
static std::mutex             g_csv_mtx;
static std::mutex             g_print_mtx;
static std::atomic<bool>      g_shutdown{false};

static void println(const std::string& s) {
    std::lock_guard<std::mutex> lk(g_print_mtx);
    std::cout << s << "\n";
}

static uint64_t now_ms() {
    return static_cast<uint64_t>(
        std::chrono::duration_cast<std::chrono::milliseconds>(
            std::chrono::system_clock::now().time_since_epoch()
        ).count()
    );
}

static double hex_to_gwei(const std::string& h) {
    try { return static_cast<double>(std::stoull(h, nullptr, 16)) / 1e9; }
    catch (...) { return 0.0; }
}

static double hex_to_bnb(const std::string& h) {
    try { return static_cast<double>(std::stoull(h, nullptr, 16)) / 1e18; }
    catch (...) { return 0.0; }
}

static void log_csv(const std::string& path,
                    const PendingTx& ptx,
                    const std::string& token,
                    const TokenEntry& entry,
                    uint64_t ms_after,
                    const std::string& kol_name) {
    std::lock_guard<std::mutex> lk(g_csv_mtx);
    bool new_file = !std::ifstream(path).good();
    std::ofstream f(path, std::ios::app);
    if (new_file)
        f << "timestamp_ms,ms_after_create,direction,kol_name,kol_address,"
             "token_address,dev_name,dev_rank,tx_hash,gas_gwei,value_bnb\n";

    f << now_ms()          << ","
      << ms_after          << ","
      << ptx.direction     << ","
      << kol_name          << ","
      << ptx.from          << ","
      << token             << ","
      << entry.dev_name    << ","
      << entry.dev_rank    << ","
      << ptx.hash          << ","
      << std::fixed << std::setprecision(2) << hex_to_gwei(ptx.gas_price) << ","
      << std::setprecision(6) << hex_to_bnb(ptx.value) << "\n";
}

static void signal_handler(int) { g_shutdown.store(true); }

int main(int argc, char* argv[]) {
    std::cout <<
        "╔══════════════════════════════════════════════════════╗\n"
        "║  probe — KOL swap detector (monitoring only)         ║\n"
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

    std::signal(SIGINT,  signal_handler);
    std::signal(SIGTERM, signal_handler);

    TokenRegistry registry;

    // ── Thread 3: Mempool Listener (constructed first so notify() can be wired) ─
    MempoolListener mempool(cfg, registry,
        [&](const PendingTx& ptx, const std::string& token, const TokenEntry& entry) {
            uint64_t ms_after = 0;
            uint64_t now = now_ms();
            if (now > entry.create_time_ms) ms_after = now - entry.create_time_ms;

            std::string kol_name = cfg.target_name_for(ptx.from);

            std::ostringstream line;
            line << "\n[HIT] " << ptx.direction
                 << "  kol=" << kol_name
                 << "  token=" << token.substr(0, 12) << "..."
                 << "  dev=" << entry.dev_name << "(#" << entry.dev_rank << ")"
                 << "  ms_after=" << ms_after
                 << "  gas=" << std::fixed << std::setprecision(1)
                 << hex_to_gwei(ptx.gas_price) << "gwei"
                 << "  val=" << std::setprecision(4)
                 << hex_to_bnb(ptx.value) << "BNB"
                 << "  tx=" << ptx.hash.substr(0, 14) << "...";
            println(line.str());

            log_csv(cfg.probe_file, ptx, token, entry, ms_after, kol_name);
            g_hits.fetch_add(1);
        }
    );
    std::thread mempool_thread([&]() { mempool.run(); });

    // ── Thread 1: Dev Monitor — calls mempool.notify() on every TOKEN_CREATE ──
    // notify() fires BEFORE the 50ms poll wakes up, eliminating the polling gap.
    DevMonitor dev_monitor(cfg, registry, [&]() { mempool.notify(); });
    std::thread dev_thread([&]() { dev_monitor.run(); });

    // ── Thread 2: TTL expiry ──────────────────────────────────────────────────
    std::thread ttl_thread([&]() {
        uint64_t watch_ms = cfg.watch_seconds * 1000ULL;
        while (!g_shutdown.load()) {
            std::this_thread::sleep_for(std::chrono::seconds(5));
            registry.expire_old(watch_ms);
        }
    });

    std::cout << "[PROBE] Watching " << cfg.dev_wallets.size()
              << " magnetic dev(s), " << cfg.targets.size() << " KOL(s)\n"
              << "[PROBE] Logging to: " << cfg.probe_file << "\n"
              << "[PROBE] Press Ctrl+C to stop\n\n";

    auto start   = std::chrono::steady_clock::now();
    auto last_hb = start;

    while (!g_shutdown.load()) {
        std::this_thread::sleep_for(std::chrono::milliseconds(200));

        auto now = std::chrono::steady_clock::now();
        if (now - last_hb >= std::chrono::seconds(30)) {
            last_hb = now;
            uint64_t up = std::chrono::duration_cast<std::chrono::seconds>(
                now - start).count();
            std::ostringstream hb;
            hb << "[ALIVE] uptime=" << up / 60 << "m" << up % 60 << "s"
               << "  watching=" << registry.watching_count() << " token(s)"
               << "  hits=" << g_hits.load();
            println(hb.str());
        }
    }

    std::cout << "\n[PROBE] Shutting down...\n";
    dev_monitor.stop();
    mempool.stop();
    dev_thread.join();
    ttl_thread.join();
    mempool_thread.join();

    std::cout << "[STATS] Total hits: " << g_hits.load() << "\n";
    return 0;
}
