#pragma once
#include "config.hpp"
#include "position_manager.hpp"
#include "sell_engine.hpp"
#include "price_tracker.hpp"
#include "exit_strategies.hpp"

#include <atomic>
#include <mutex>
#include <condition_variable>
#include <queue>
#include <string>
#include <functional>

namespace snipe {

class ExitManager {
public:
    ExitManager(const Config& cfg,
                PositionManager& positions,
                SellEngine& sell_engine);

    ~ExitManager();
    ExitManager(const ExitManager&) = delete;
    ExitManager& operator=(const ExitManager&) = delete;

    // Called when a buy tx is submitted. Registers the token for exit tracking.
    // entry_price and original_tokens are 0 initially — set when TokenPurchase event arrives.
    void on_buy(const std::string& token, const std::string& mode);

    // Called from PriceTracker's thread for every TOKEN_PURCHASE/SALE event.
    // Quickly updates position state, enqueues sell signals if needed.
    void on_price(const std::string& token,
                  double price_bnb,
                  double tokens_amount,
                  double bnb_amount,
                  bool   is_sell,
                  const std::string& actor);

    // Background thread: tick-based exits (max_hold, time_decay) + sell queue drain.
    void run();
    void stop();

private:
    struct SellRequest {
        std::string token;
        double      fraction  = 1.0;
        bool        emergency = false;
        std::string reason;
    };

    void enqueue_sell(const std::string& token, const ExitSignal& sig);
    void drain_sell_queue();
    void execute_sell(const std::string& token, double fraction,
                      bool emergency, const std::string& reason);
    void tick_positions();

    const Config&     cfg_;
    PositionManager&  positions_;
    SellEngine&       sell_engine_;

    std::atomic<bool>       running_{false};
    std::mutex              sell_mtx_;
    std::condition_variable sell_cv_;
    std::queue<SellRequest> sell_queue_;
};

} // namespace snipe
