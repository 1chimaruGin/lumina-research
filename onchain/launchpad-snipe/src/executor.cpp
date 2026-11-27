#include "executor.hpp"
#include "types.hpp"
#include "hex_utils.hpp"

#include <curl/curl.h>
#include <nlohmann/json.hpp>

#include <stdexcept>
#include <iostream>

using json = nlohmann::json;

namespace snipe {

static size_t curl_write_cb(void* contents, size_t size, size_t nmemb, std::string* out) {
    out->append(static_cast<char*>(contents), size * nmemb);
    return size * nmemb;
}

static json rpc_call_impl(CURL* curl, std::mutex& mtx, const std::string& body) {
    std::lock_guard<std::mutex> lock(mtx);
    std::string response;

    curl_easy_setopt(curl, CURLOPT_POSTFIELDS, body.c_str());
    curl_easy_setopt(curl, CURLOPT_POSTFIELDSIZE, static_cast<long>(body.size()));
    curl_easy_setopt(curl, CURLOPT_WRITEDATA, &response);

    CURLcode res = curl_easy_perform(curl);
    if (res != CURLE_OK)
        throw std::runtime_error(std::string("CURL: ") + curl_easy_strerror(res));

    return json::parse(response, nullptr, false);
}

Executor::Executor(const std::string& rpc_url)
    : rpc_url_(rpc_url), curl_(nullptr), headers_(nullptr), req_id_(1)
{
    curl_ = curl_easy_init();
    if (!curl_) throw std::runtime_error("Failed to init curl");

    curl_easy_setopt(curl_, CURLOPT_URL, rpc_url_.c_str());
    curl_easy_setopt(curl_, CURLOPT_POST, 1L);
    curl_easy_setopt(curl_, CURLOPT_WRITEFUNCTION, curl_write_cb);
    curl_easy_setopt(curl_, CURLOPT_TCP_KEEPALIVE, 1L);
    curl_easy_setopt(curl_, CURLOPT_TCP_NODELAY, 1L);
    curl_easy_setopt(curl_, CURLOPT_FORBID_REUSE, 0L);
    curl_easy_setopt(curl_, CURLOPT_FRESH_CONNECT, 0L);
    curl_easy_setopt(curl_, CURLOPT_CONNECTTIMEOUT, 5L);
    curl_easy_setopt(curl_, CURLOPT_TIMEOUT, 10L);

    headers_ = curl_slist_append(headers_, "Content-Type: application/json");
    curl_easy_setopt(curl_, CURLOPT_HTTPHEADER, headers_);
}

Executor::~Executor() {
    if (headers_) curl_slist_free_all(headers_);
    if (curl_) curl_easy_cleanup(curl_);
}

std::string Executor::send_raw_tx(const std::string& signed_tx_hex) {
    Timer t;
    json req = {
        {"jsonrpc", "2.0"},
        {"id", req_id_.fetch_add(1)},
        {"method", "eth_sendRawTransaction"},
        {"params", {signed_tx_hex}}
    };
    auto resp = rpc_call_impl(curl_, mtx_, req.dump());
    double ms = t.elapsed_ms();

    if (resp.contains("error")) {
        std::cerr << "[EXEC] eth_sendRawTransaction error: "
                  << resp["error"].dump() << " (" << ms << "ms)\n";
        return "";
    }
    std::string tx_hash = resp.value("result", "");
    std::cout << "[EXEC] TX submitted: " << tx_hash << " (" << ms << "ms)\n";
    return tx_hash;
}

uint64_t Executor::get_nonce(const std::string& addr) {
    json req = {
        {"jsonrpc", "2.0"},
        {"id", req_id_.fetch_add(1)},
        {"method", "eth_getTransactionCount"},
        {"params", {addr, "pending"}}
    };
    auto resp = rpc_call_impl(curl_, mtx_, req.dump());
    if (resp.contains("result"))
        return std::stoull(resp["result"].get<std::string>(), nullptr, 16);
    throw std::runtime_error("Failed to get nonce");
}

uint64_t Executor::get_gas_price_gwei() {
    json req = {
        {"jsonrpc", "2.0"},
        {"id", req_id_.fetch_add(1)},
        {"method", "eth_gasPrice"},
        {"params", json::array()}
    };
    auto resp = rpc_call_impl(curl_, mtx_, req.dump());
    if (resp.contains("result")) {
        uint64_t wei = std::stoull(resp["result"].get<std::string>(), nullptr, 16);
        return wei / 1000000000ULL;
    }
    return 5; // fallback 5 gwei
}

uint64_t Executor::get_block_number() {
    json req = {
        {"jsonrpc", "2.0"},
        {"id", req_id_.fetch_add(1)},
        {"method", "eth_blockNumber"},
        {"params", json::array()}
    };
    auto resp = rpc_call_impl(curl_, mtx_, req.dump());
    if (resp.contains("result"))
        return std::stoull(resp["result"].get<std::string>(), nullptr, 16);
    return 0;
}

double Executor::get_balance_bnb(const std::string& addr) {
    json req = {
        {"jsonrpc", "2.0"},
        {"id", req_id_.fetch_add(1)},
        {"method", "eth_getBalance"},
        {"params", {addr, "latest"}}
    };
    auto resp = rpc_call_impl(curl_, mtx_, req.dump());
    if (resp.contains("result")) {
        auto hex_str = resp["result"].get<std::string>();
        auto h = hex::strip_0x(hex_str);
        __uint128_t wei = 0;
        for (auto c : h) {
            wei = (wei << 4) | hex::HEX_TABLE[static_cast<uint8_t>(c)];
        }
        return static_cast<double>(wei) / 1e18;
    }
    return 0.0;
}

std::string Executor::get_block_by_number(uint64_t block_num, bool full_txs) {
    char buf[32];
    snprintf(buf, sizeof(buf), "0x%llx", static_cast<unsigned long long>(block_num));
    json req = {
        {"jsonrpc", "2.0"},
        {"id", req_id_.fetch_add(1)},
        {"method", "eth_getBlockByNumber"},
        {"params", {std::string(buf), full_txs}}
    };
    auto resp = rpc_call_impl(curl_, mtx_, req.dump());
    if (resp.contains("result") && !resp["result"].is_null()) {
        return resp["result"].dump();
    }
    return "";
}

std::string Executor::get_transaction_receipt(const std::string& tx_hash) {
    json req = {
        {"jsonrpc", "2.0"},
        {"id", req_id_.fetch_add(1)},
        {"method", "eth_getTransactionReceipt"},
        {"params", {tx_hash}}
    };
    auto resp = rpc_call_impl(curl_, mtx_, req.dump());
    if (resp.contains("result") && !resp["result"].is_null()) {
        return resp["result"].dump();
    }
    return "";
}

void Executor::warmup() {
    Timer t;
    get_block_number();
    std::cout << "[EXEC] Warmup: " << t.elapsed_ms() << "ms\n";
    Timer t2;
    get_block_number();
    std::cout << "[EXEC] Keep-alive: " << t2.elapsed_ms() << "ms\n";
}

}  // namespace snipe
