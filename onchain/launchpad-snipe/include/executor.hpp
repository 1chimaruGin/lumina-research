#pragma once

#include <string>
#include <cstdint>
#include <mutex>
#include <atomic>

struct curl_slist;
typedef void CURL;

namespace snipe {

class Executor {
public:
    explicit Executor(const std::string& rpc_url);
    ~Executor();

    Executor(const Executor&) = delete;
    Executor& operator=(const Executor&) = delete;

    std::string send_raw_tx(const std::string& signed_tx_hex);
    uint64_t get_nonce(const std::string& addr);
    uint64_t get_gas_price_gwei();
    uint64_t get_block_number();
    double get_balance_bnb(const std::string& addr);
    std::string get_block_by_number(uint64_t block_num, bool full_txs = true);
    std::string get_transaction_receipt(const std::string& tx_hash);
    void warmup();

private:
    std::string rpc_url_;
    CURL* curl_;
    struct curl_slist* headers_;
    std::atomic<int> req_id_;
    std::mutex mtx_;
};

}  // namespace snipe
