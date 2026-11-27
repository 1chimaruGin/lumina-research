#include "submitter.hpp"

#include <curl/curl.h>
#include <nlohmann/json.hpp>

#include <future>
#include <iostream>
#include <stdexcept>

using json = nlohmann::json;

namespace snipe {

// ── HTTP helpers ──────────────────────────────────────────────────────────────

static size_t curl_write(void* p, size_t sz, size_t n, std::string* out) {
    out->append(static_cast<char*>(p), sz * n);
    return sz * n;
}

static std::string http_post(const std::string& url, const std::string& body,
                             const std::string& api_key = "") {
    std::string response;
    CURL* curl = curl_easy_init();
    if (!curl) return "";

    struct curl_slist* hdrs = nullptr;
    hdrs = curl_slist_append(hdrs, "Content-Type: application/json");
    if (!api_key.empty()) {
        std::string auth = "Authorization: Bearer " + api_key;
        hdrs = curl_slist_append(hdrs, auth.c_str());
    }
    curl_easy_setopt(curl, CURLOPT_URL,           url.c_str());
    curl_easy_setopt(curl, CURLOPT_POST,          1L);
    curl_easy_setopt(curl, CURLOPT_POSTFIELDS,    body.c_str());
    curl_easy_setopt(curl, CURLOPT_POSTFIELDSIZE, (long)body.size());
    curl_easy_setopt(curl, CURLOPT_HTTPHEADER,    hdrs);
    curl_easy_setopt(curl, CURLOPT_WRITEFUNCTION, curl_write);
    curl_easy_setopt(curl, CURLOPT_WRITEDATA,     &response);
    curl_easy_setopt(curl, CURLOPT_CONNECTTIMEOUT, 3L);
    curl_easy_setopt(curl, CURLOPT_TIMEOUT,        8L);
    curl_easy_setopt(curl, CURLOPT_TCP_NODELAY,    1L);

    curl_easy_perform(curl);
    curl_slist_free_all(hdrs);
    curl_easy_cleanup(curl);
    return response;
}

static SubmitResult parse_result(const std::string& resp, const std::string& provider) {
    SubmitResult r;
    r.provider = provider;
    auto parsed = json::parse(resp, nullptr, false);
    if (parsed.is_discarded()) {
        r.error = "invalid JSON: " + resp.substr(0, 80);
        return r;
    }
    if (parsed.contains("error")) {
        r.error = parsed["error"].dump().substr(0, 120);
        return r;
    }
    if (parsed.contains("result") && parsed["result"].is_string()) {
        r.tx_hash = parsed["result"].get<std::string>();
        r.success = !r.tx_hash.empty() && r.tx_hash != "0x";
    }
    return r;
}

// ── Submitter ─────────────────────────────────────────────────────────────────

Submitter::Submitter(const std::string& rpc_url, const std::string& puissant_url,
                     const std::string& blockrazor_url, const std::string& blockrazor_key)
    : rpc_url_(rpc_url), puissant_url_(puissant_url),
      blockrazor_url_(blockrazor_url), blockrazor_key_(blockrazor_key) {}

SubmitResult Submitter::send_rpc(const std::string& raw_tx) const {
    std::string body = json{
        {"jsonrpc", "2.0"}, {"id", 1},
        {"method", "eth_sendRawTransaction"},
        {"params", {raw_tx}}
    }.dump();
    auto resp = http_post(rpc_url_, body);
    auto r = parse_result(resp, "quicknode");
    if (!r.success)
        std::cerr << "[SUBMIT] quicknode: " << r.error << "\n";
    else
        std::cout << "[SUBMIT] quicknode: " << r.tx_hash.substr(0, 18) << "...\n";
    return r;
}

SubmitResult Submitter::send_puissant(const std::string& raw_tx) const {
    if (puissant_url_.empty()) return {};
    std::string body = json{
        {"jsonrpc", "2.0"}, {"id", 1},
        {"method", "eth_sendRawTransaction"},
        {"params", {raw_tx}}
    }.dump();
    auto resp = http_post(puissant_url_, body);
    auto r = parse_result(resp, "puissant");
    if (!r.success)
        std::cerr << "[SUBMIT] puissant: " << r.error << "\n";
    else
        std::cout << "[SUBMIT] puissant: " << r.tx_hash.substr(0, 18) << "...\n";
    return r;
}

SubmitResult Submitter::send_blockrazor(const std::string& raw_tx) const {
    if (blockrazor_url_.empty() || blockrazor_key_.empty()) return {};
    std::string body = json{
        {"jsonrpc", "2.0"}, {"id", 1},
        {"method", "eth_sendRawTransaction"},
        {"params", {raw_tx}}
    }.dump();
    auto resp = http_post(blockrazor_url_, body, blockrazor_key_);
    auto r = parse_result(resp, "blockrazor");
    if (!r.success)
        std::cerr << "[SUBMIT] blockrazor: " << r.error << "\n";
    else
        std::cout << "[SUBMIT] blockrazor: " << r.tx_hash.substr(0, 18) << "...\n";
    return r;
}

SubmitResult Submitter::send(const std::string& raw_tx_hex, TradeMode mode) const {
    if (mode == TradeMode::COPY) {
        // Copy mode: single submission to QuickNode only
        return send_rpc(raw_tx_hex);
    }

    // FRONT_RUN / FAST_COPY: fire all providers in parallel
    std::vector<std::future<SubmitResult>> futures;
    futures.push_back(std::async(std::launch::async,
        [this, &raw_tx_hex]() { return send_rpc(raw_tx_hex); }));

    if (!puissant_url_.empty())
        futures.push_back(std::async(std::launch::async,
            [this, &raw_tx_hex]() { return send_puissant(raw_tx_hex); }));

    if (!blockrazor_url_.empty() && !blockrazor_key_.empty())
        futures.push_back(std::async(std::launch::async,
            [this, &raw_tx_hex]() { return send_blockrazor(raw_tx_hex); }));

    SubmitResult best;
    for (auto& f : futures) {
        auto r = f.get();
        if (r.success && !best.success) best = r;
        if (!r.success && best.error.empty()) best = r;
    }
    return best;
}

} // namespace snipe
