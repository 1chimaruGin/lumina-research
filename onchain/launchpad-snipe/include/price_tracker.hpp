#pragma once
#include "config.hpp"

#include <functional>
#include <atomic>
#include <string>

namespace snipe {

// Fired for every TOKEN_PURCHASE or TOKEN_SALE event on PROXY_MANAGER.
// ExitManager filters by its own watched tokens.
//
//  token        — 0x-prefixed lowercase token address
//  price_bnb    — BNB per token (totalFunds / tokenReserve)
//  tokens_amount— tokensOut (purchase) or tokensIn (sale)  [in token-wei units]
//  bnb_amount   — bnbIn (purchase) or bnbOut (sale)        [in BNB-wei units]
//  is_sell      — false = purchase, true = sale
//  actor        — buyer or seller address (0x-prefixed lowercase)
using PriceCallback = std::function<void(
    const std::string& token,
    double price_bnb,
    double tokens_amount,
    double bnb_amount,
    bool   is_sell,
    const std::string& actor)>;

class PriceTracker {
public:
    PriceTracker(const Config& cfg, PriceCallback cb);
    ~PriceTracker();

    PriceTracker(const PriceTracker&) = delete;
    PriceTracker& operator=(const PriceTracker&) = delete;

    void run();
    void stop();
    bool is_running() const { return running_.load(); }

private:
    void connect_and_subscribe();
    void handle_log(const std::string& topic0, const std::string& data);

    const Config& cfg_;
    PriceCallback on_price_;

    std::atomic<bool> running_{false};
    std::atomic<int>  ws_fd_{-1};
};

} // namespace snipe
