#include "decision.hpp"
#include "hex_utils.hpp"

#include <curl/curl.h>
#include <nlohmann/json.hpp>

#include <iostream>
#include <stdexcept>
#include <algorithm>

using json = nlohmann::json;

namespace snipe {

// ── helpers ───────────────────────────────────────────────────────────────────

static size_t curl_write(void* p, size_t sz, size_t n, std::string* out) {
    out->append(static_cast<char*>(p), sz * n);
    return sz * n;
}

static std::string rpc_post(const std::string& url, const std::string& body,
                            long timeout_ms = 500) {
    std::string response;
    CURL* curl = curl_easy_init();
    if (!curl) return "";

    struct curl_slist* hdrs = nullptr;
    hdrs = curl_slist_append(hdrs, "Content-Type: application/json");
    curl_easy_setopt(curl, CURLOPT_URL,           url.c_str());
    curl_easy_setopt(curl, CURLOPT_POST,          1L);
    curl_easy_setopt(curl, CURLOPT_POSTFIELDS,    body.c_str());
    curl_easy_setopt(curl, CURLOPT_POSTFIELDSIZE, (long)body.size());
    curl_easy_setopt(curl, CURLOPT_HTTPHEADER,    hdrs);
    curl_easy_setopt(curl, CURLOPT_WRITEFUNCTION, curl_write);
    curl_easy_setopt(curl, CURLOPT_WRITEDATA,     &response);
    curl_easy_setopt(curl, CURLOPT_TIMEOUT_MS,    timeout_ms);
    curl_easy_setopt(curl, CURLOPT_TCP_NODELAY,   1L);

    curl_easy_perform(curl);
    curl_slist_free_all(hdrs);
    curl_easy_cleanup(curl);
    return response;
}

// ── DecisionEngine ────────────────────────────────────────────────────────────

DecisionEngine::DecisionEngine(const Config& cfg, PositionManager& positions,
                               const std::string& rpc_url)
    : cfg_(cfg), positions_(positions), rpc_url_(rpc_url) {}

TradeMode DecisionEngine::select_mode(double kol_gas_gwei, double& out_our_gas) const {
    // If global override is set, use it directly
    if (cfg_.mode != "auto") {
        if (cfg_.mode == "front_run") {
            out_our_gas = kol_gas_gwei + 2.0;
            return TradeMode::FRONT_RUN;
        }
        if (cfg_.mode == "fast_copy") {
            out_our_gas = cfg_.fast_copy_gas_gwei;
            return TradeMode::FAST_COPY;
        }
        // "copy" or unknown
        out_our_gas = cfg_.copy_gas_gwei;
        return TradeMode::COPY;
    }

    // Auto-degrade
    if (kol_gas_gwei + 2.0 <= cfg_.front_run_max_gas_gwei) {
        out_our_gas = kol_gas_gwei + 2.0;
        return TradeMode::FRONT_RUN;
    }
    if (kol_gas_gwei <= cfg_.fast_copy_kol_max) {
        out_our_gas = cfg_.fast_copy_gas_gwei;
        return TradeMode::FAST_COPY;
    }
    out_our_gas = cfg_.copy_gas_gwei;
    return TradeMode::COPY;
}

double DecisionEngine::fetch_mcap_usd(const std::string& token) const {
    // Call getTotalFunds(token) on PROXY_MANAGER to get BNB in bonding curve.
    // Function selector: keccak256("totalFunds(address)") → first 4 bytes.
    // Precomputed: 0x47f1af42
    // Alternatively: query via eth_call with data = selector + padded address.
    // Returns mcap_usd = totalFunds_wei / 1e18 * bnb_price_usd.

    // Pad token address to 32 bytes
    std::string addr = hex::lowercase(token);
    if (addr.size() >= 2 && addr[0] == '0' && addr[1] == 'x') addr = addr.substr(2);
    std::string padded = std::string(24, '0') + addr;  // 64 hex chars

    std::string call_data = "0x47f1af42" + padded;

    std::string body = json{
        {"jsonrpc", "2.0"}, {"id", 1},
        {"method", "eth_call"},
        {"params", {
            {{"to", cfg_.proxy_manager}, {"data", call_data}},
            "latest"
        }}
    }.dump();

    std::string resp = rpc_post(rpc_url_, body, 500);
    if (resp.empty()) return -1.0;

    auto parsed = json::parse(resp, nullptr, false);
    if (parsed.is_discarded() || !parsed.contains("result")) return -1.0;

    std::string result = parsed["result"].get<std::string>();
    if (result == "0x" || result.empty()) return -1.0;

    // Parse hex result as uint256 (BNB wei in bonding curve)
    try {
        // Use unsigned long long (handles values up to ~18 BNB before overflow,
        // sufficient since max bonding curve is ~24 BNB)
        uint64_t funds_wei = std::stoull(result, nullptr, 16);
        double funds_bnb = static_cast<double>(funds_wei) / 1e18;
        return funds_bnb * cfg_.bnb_price_usd;
    } catch (...) {
        return -1.0;
    }
}

Decision DecisionEngine::evaluate(const PendingTx& ptx,
                                  const std::string& token,
                                  const TokenEntry& entry,
                                  uint64_t ms_after_create) const {
    Decision d;

    std::string kol_name = cfg_.target_name_for(ptx.from);

    // Gate 1: KOL in execution list
    bool kol_active = std::find(cfg_.execution_kols.begin(),
                                cfg_.execution_kols.end(),
                                kol_name) != cfg_.execution_kols.end();
    if (!kol_active) {
        d.reason = "kol '" + kol_name + "' not in execution_kols";
        return d;
    }

    // Gate 2: must be a BUY
    if (ptx.direction != "BUY") {
        d.reason = "not a buy (direction=" + ptx.direction + ")";
        return d;
    }

    // Gate 3: freshness — ms_after_create
    if (ms_after_create > cfg_.max_ms_after_create) {
        d.reason = "stale signal (" + std::to_string(ms_after_create) + "ms > "
                   + std::to_string(cfg_.max_ms_after_create) + "ms)";
        return d;
    }

    // Gate 4: no existing open position on this token
    if (positions_.is_open(token)) {
        d.reason = "already in position on " + token.substr(0, 12) + "...";
        return d;
    }

    // Gate 5: daily budget
    double size = cfg_.trade_amount_bnb;

    // Boost: multi-KOL
    int kol_hits = positions_.kol_hit_count(token);
    if (kol_hits >= 2) {
        size *= cfg_.multi_kol_size_multiplier;
        std::cout << "[DECIDE] Multi-KOL boost x" << cfg_.multi_kol_size_multiplier
                  << " (" << kol_hits << " KOLs)\n";
    }

    if (positions_.daily_spent_bnb() + size > cfg_.daily_budget_bnb) {
        d.reason = "daily budget exhausted ("
                   + std::to_string(positions_.daily_spent_bnb()) + " + "
                   + std::to_string(size) + " > "
                   + std::to_string(cfg_.daily_budget_bnb) + " BNB)";
        return d;
    }

    // Gate 6: mcap check (RPC, 500ms timeout; on error → proceed)
    double mcap = fetch_mcap_usd(token);
    if (mcap > 0 && mcap > cfg_.max_mcap_usd) {
        d.reason = "mcap too high ($" + std::to_string(static_cast<int>(mcap))
                   + " > $" + std::to_string(static_cast<int>(cfg_.max_mcap_usd)) + ")";
        return d;
    }
    if (mcap < 0) {
        std::cout << "[DECIDE] mcap fetch failed — proceeding without gate\n";
    }

    // All gates passed — select mode and gas
    double kol_gas_gwei = static_cast<double>(
        std::stoull(ptx.gas_price, nullptr, 16)) / 1e9;

    double our_gas;
    TradeMode mode;

    if (ptx.detection_type == DetectionType::CONFIRMED) {
        // Tx already mined — front-run and fast-copy are impossible.
        // Force COPY regardless of global mode override.
        our_gas = cfg_.copy_gas_gwei;
        mode    = TradeMode::COPY;
        std::cout << "[DECIDE] CONFIRMED detection — forced COPY mode\n";
    } else {
        mode = select_mode(kol_gas_gwei, our_gas);
    }

    d.action   = Decision::Action::TRADE;
    d.mode     = mode;
    d.size_bnb = size;
    d.gas_gwei = our_gas;

    std::cout << "[DECIDE] TRADE  mode=" << mode_str(mode)
              << "  kol_gas=" << kol_gas_gwei << "  our_gas=" << our_gas
              << "  size=" << size << "BNB"
              << "  kol=" << kol_name << "\n";

    return d;
}

} // namespace snipe
