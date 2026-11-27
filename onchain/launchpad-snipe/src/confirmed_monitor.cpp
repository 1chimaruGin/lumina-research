#include "confirmed_monitor.hpp"
#include "calldata_utils.hpp"
#include "hex_utils.hpp"

#include <nlohmann/json.hpp>
#include <curl/curl.h>

#include <iostream>
#include <thread>
#include <chrono>
#include <iomanip>
#include <sstream>

using json = nlohmann::json;

namespace snipe {

static size_t curl_write(void* p, size_t sz, size_t n, std::string* out) {
    out->append(static_cast<char*>(p), sz * n);
    return sz * n;
}

static std::string http_post(const std::string& url, const std::string& body) {
    std::string response;
    CURL* curl = curl_easy_init();
    if (!curl) return {};

    struct curl_slist* hdrs = nullptr;
    hdrs = curl_slist_append(hdrs, "Content-Type: application/json");
    curl_easy_setopt(curl, CURLOPT_URL,            url.c_str());
    curl_easy_setopt(curl, CURLOPT_POST,           1L);
    curl_easy_setopt(curl, CURLOPT_POSTFIELDS,     body.c_str());
    curl_easy_setopt(curl, CURLOPT_POSTFIELDSIZE,  (long)body.size());
    curl_easy_setopt(curl, CURLOPT_HTTPHEADER,     hdrs);
    curl_easy_setopt(curl, CURLOPT_WRITEFUNCTION,  curl_write);
    curl_easy_setopt(curl, CURLOPT_WRITEDATA,      &response);
    curl_easy_setopt(curl, CURLOPT_CONNECTTIMEOUT, 3L);
    curl_easy_setopt(curl, CURLOPT_TIMEOUT,        5L);
    curl_easy_setopt(curl, CURLOPT_TCP_NODELAY,    1L);

    curl_easy_perform(curl);
    curl_slist_free_all(hdrs);
    curl_easy_cleanup(curl);
    return response;
}

// ── ConfirmedMonitor ──────────────────────────────────────────────────────────
ConfirmedMonitor::ConfirmedMonitor(const Config& cfg, TokenRegistry& registry,
                                   OnKolSignalCallback cb)
    : cfg_(cfg), registry_(registry), on_signal_(std::move(cb)) {}

ConfirmedMonitor::~ConfirmedMonitor() { stop(); }

void ConfirmedMonitor::stop() { running_.store(false); }

void ConfirmedMonitor::run() {
    if (cfg_.rpc_url.empty()) {
        std::cerr << "[CONFIRMED] No RPC URL — disabled\n";
        return;
    }
    if (cfg_.targets.empty()) {
        std::cerr << "[CONFIRMED] No KOL targets — disabled\n";
        return;
    }

    running_.store(true);
    std::cout << "[CONFIRMED] Watching new blocks via HTTP poll — no WSS slot used\n";

    uint64_t last_block = 0;
    bool initialized = false;

    while (running_.load()) {
        std::this_thread::sleep_for(std::chrono::milliseconds(500));

        uint64_t current_block = fetch_block_number();
        if (current_block == 0) continue;

        if (!initialized) {
            last_block = current_block;
            initialized = true;
            std::cout << "[CONFIRMED] Starting at block " << current_block << "\n";
            continue;
        }

        if (current_block <= last_block) continue;

        // Only fetch full blocks when we're actually watching tokens.
        if (registry_.watching_count() == 0) {
            last_block = current_block;  // advance silently — no tokens to check
            continue;
        }

        // Process all new blocks (normally just 1; catch up if we were slow)
        for (uint64_t bn = last_block + 1; bn <= current_block && running_.load(); ++bn) {
            auto block = fetch_block(bn);
            if (!block.is_null() && block.is_object()) scan_block(block);
        }
        last_block = current_block;
    }
}

uint64_t ConfirmedMonitor::fetch_block_number() const {
    std::string body = json{
        {"jsonrpc", "2.0"}, {"id", 1},
        {"method", "eth_blockNumber"},
        {"params", json::array()}
    }.dump();

    std::string resp = http_post(cfg_.rpc_url, body);
    if (resp.empty()) return 0;

    auto parsed = json::parse(resp, nullptr, false);
    if (parsed.is_discarded() || !parsed.contains("result")) return 0;

    try {
        return std::stoull(parsed["result"].get<std::string>(), nullptr, 16);
    } catch (...) { return 0; }
}

nlohmann::json ConfirmedMonitor::fetch_block(uint64_t block_number) const {
    // Encode block number as hex
    std::ostringstream hex;
    hex << "0x" << std::hex << block_number;

    std::string body = json{
        {"jsonrpc", "2.0"}, {"id", 1},
        {"method", "eth_getBlockByNumber"},
        {"params", {hex.str(), true}}   // true = include full tx objects
    }.dump();

    std::string resp = http_post(cfg_.rpc_url, body);
    if (resp.empty()) return {};

    auto parsed = json::parse(resp, nullptr, false);
    if (parsed.is_discarded() || !parsed.contains("result")) return {};
    return parsed["result"];
}

void ConfirmedMonitor::scan_block(const json& block) {
    if (!block.is_object()) return;

    uint64_t block_number = 0;
    if (block.contains("number") && block["number"].is_string()) {
        try { block_number = std::stoull(block["number"].get<std::string>(), nullptr, 16); }
        catch (...) {}
    }

    auto& txs = block["transactions"];
    if (!txs.is_array()) return;

    for (const auto& tx : txs) {
        if (!tx.is_object()) continue;

        auto str = [&](const char* key, const char* def = "") -> std::string {
            if (!tx.contains(key)) return def;
            const auto& v = tx[key];
            return v.is_string() ? v.get<std::string>() : def;
        };

        std::string from  = str("from");
        std::string to    = str("to");
        std::string input = str("input");

        if (from.empty() || to.empty() || input.empty()) continue;

        auto from_lc = hex::lowercase(from);
        if (!cfg_.is_target(from_lc)) continue;
        if (hex::lowercase(to) != cfg_.aggregator) continue;
        if (input.size() < 10) continue;
        if (hex::lowercase(input.substr(0, 10)) != SWAP_SELECTOR_4MEME) continue;

        std::string token = scan_calldata_for_watched(input, [this](const std::string& addr) {
            return registry_.is_watching(addr);
        });
        if (token.empty()) continue;

        TokenEntry entry;
        if (!registry_.get_entry(token, entry)) continue;

        PendingTx ptx;
        ptx.received_at    = std::chrono::steady_clock::now();
        ptx.detection_type = DetectionType::CONFIRMED;
        ptx.block_number   = block_number;
        ptx.hash           = str("hash");
        ptx.from           = from_lc;
        ptx.to             = hex::lowercase(to);
        ptx.input          = input;
        ptx.value          = str("value",    "0x0");
        ptx.gas_price      = str("gasPrice", "0x0");
        ptx.gas            = str("gas",      "0x0");
        ptx.direction      = classify_direction(input, token, ptx.value);
        if (tx.contains("nonce") && tx["nonce"].is_string()) {
            try { ptx.nonce = std::stoull(tx["nonce"].get<std::string>(), nullptr, 16); }
            catch (...) {}
        }

        on_signal_(ptx, token, entry);
    }
}

} // namespace snipe
