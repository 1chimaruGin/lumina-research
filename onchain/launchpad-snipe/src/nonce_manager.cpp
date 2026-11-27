#include "nonce_manager.hpp"

#include <curl/curl.h>
#include <nlohmann/json.hpp>
#include <stdexcept>
#include <string>

using json = nlohmann::json;

namespace snipe {

static size_t curl_write(void* p, size_t sz, size_t n, std::string* out) {
    out->append(static_cast<char*>(p), sz * n);
    return sz * n;
}

void NonceManager::init(const std::string& rpc_url, const std::string& address) {
    std::string body = json{
        {"jsonrpc", "2.0"}, {"id", 1},
        {"method", "eth_getTransactionCount"},
        {"params", {address, "pending"}}
    }.dump();

    std::string response;
    CURL* curl = curl_easy_init();
    if (!curl) throw std::runtime_error("NonceManager: curl_easy_init failed");

    struct curl_slist* hdrs = nullptr;
    hdrs = curl_slist_append(hdrs, "Content-Type: application/json");
    curl_easy_setopt(curl, CURLOPT_URL,           rpc_url.c_str());
    curl_easy_setopt(curl, CURLOPT_POST,          1L);
    curl_easy_setopt(curl, CURLOPT_POSTFIELDS,    body.c_str());
    curl_easy_setopt(curl, CURLOPT_POSTFIELDSIZE, (long)body.size());
    curl_easy_setopt(curl, CURLOPT_HTTPHEADER,    hdrs);
    curl_easy_setopt(curl, CURLOPT_WRITEFUNCTION, curl_write);
    curl_easy_setopt(curl, CURLOPT_WRITEDATA,     &response);
    curl_easy_setopt(curl, CURLOPT_TIMEOUT,       5L);
    curl_easy_setopt(curl, CURLOPT_TCP_NODELAY,   1L);

    CURLcode rc = curl_easy_perform(curl);
    curl_slist_free_all(hdrs);
    curl_easy_cleanup(curl);

    if (rc != CURLE_OK)
        throw std::runtime_error(std::string("NonceManager: RPC error: ") + curl_easy_strerror(rc));

    auto parsed = json::parse(response, nullptr, false);
    if (parsed.is_discarded() || !parsed.contains("result"))
        throw std::runtime_error("NonceManager: invalid RPC response: " + response);

    uint64_t n = std::stoull(parsed["result"].get<std::string>(), nullptr, 16);
    nonce_.store(n, std::memory_order_relaxed);
    initialised_.store(true, std::memory_order_release);
}

uint64_t NonceManager::next() {
    if (!initialised_.load(std::memory_order_acquire))
        throw std::runtime_error("NonceManager: call init() first");
    return nonce_.fetch_add(1, std::memory_order_relaxed);
}

} // namespace snipe
