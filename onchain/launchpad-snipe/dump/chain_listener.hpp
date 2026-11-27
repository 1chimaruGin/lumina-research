#pragma once

#include "types.hpp"
#include "config.hpp"

#include <functional>
#include <atomic>
#include <string>
#include <cstdint>

namespace snipe {

using OnBlockCallback = std::function<void(uint64_t block_number)>;

class ChainListener {
public:
    using OnTradeCallback = std::function<void(const TokenPurchaseEvent&)>;

    ChainListener(const Config& cfg, OnTradeCallback on_trade, OnBlockCallback on_block);
    ~ChainListener();

    ChainListener(const ChainListener&) = delete;
    ChainListener& operator=(const ChainListener&) = delete;

    void run();
    void stop();
    bool is_running() const { return running_.load(); }

private:
    const Config& cfg_;
    OnTradeCallback on_trade_;
    OnBlockCallback on_block_;
    std::atomic<bool> running_{false};

    std::string log_sub_id_;
    std::string head_sub_id_;

    void connect_and_subscribe();
    void handle_log_event(const std::string& log_json);
    void handle_new_head(const std::string& header_json);
    bool decode_token_purchase(const std::string& data_hex,
                               const std::string& block_number_hex,
                               const std::string& tx_hash,
                               TokenPurchaseEvent& evt);
};

}  // namespace snipe
