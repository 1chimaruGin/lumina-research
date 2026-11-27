#include "exit_manager.hpp"

#include <iostream>
#include <thread>
#include <chrono>

namespace snipe {

ExitManager::ExitManager(const Config& cfg,
                          PositionManager& positions,
                          SellEngine& sell_engine)
    : cfg_(cfg), positions_(positions), sell_engine_(sell_engine) {}

ExitManager::~ExitManager() { stop(); }

void ExitManager::stop() {
    running_.store(false);
    sell_cv_.notify_all();
}

// ── on_buy ────────────────────────────────────────────────────────────────────
// Just logs; the position is already in PositionManager from main_sniper.
// entry_price and original_tokens will be set by the first TokenPurchase event.
void ExitManager::on_buy(const std::string& token, const std::string& mode) {
    std::cout << "[EXIT_MGR] Tracking new position  token=" << token.substr(0, 12)
              << "...  mode=" << mode << "  waiting for first price event\n";
}

// ── on_price ──────────────────────────────────────────────────────────────────
// Called from PriceTracker's thread. Uses modify_position() to update state
// atomically under the PositionManager mutex — no TOCTOU with execute_sell.
void ExitManager::on_price(const std::string& token,
                             double price_bnb,
                             double tokens_amount,
                             double bnb_amount,
                             bool   is_sell,
                             const std::string& actor) {
    // Quick check: do we even have this token? (avoids lock on every event)
    {
        Position snap;
        if (!positions_.get_position(token, snap)) return;
        if (snap.closed) return;
    }

    ExitSignal sig;

    // All state changes under the PositionManager mutex — eliminates TOCTOU
    // with the execute_sell path that runs in ExitManager's own thread.
    positions_.modify_position(token, [&](Position& pos) {
        // ── First event for this position: initialise entry state ─────────────
        if (!pos.buy_confirmed && !is_sell && actor == cfg_.our_address) {
            pos.entry_price      = price_bnb;
            pos.current_price    = price_bnb;
            pos.peak_price       = price_bnb;
            pos.original_tokens  = tokens_amount;  // token-wei from tokensOut
            pos.remaining_tokens = tokens_amount;
            pos.buy_confirmed    = true;

            // Initial SL = entry × (1 + sl_pct/100); sl_pct is clamped >= -100 at load
            double sl_mult = 1.0 + cfg_.exit.ladder.sl_pct / 100.0;
            pos.sl_price = price_bnb * sl_mult;

            std::cout << "[EXIT_MGR] Entry confirmed  token=" << token.substr(0, 12)
                      << "...  price=" << price_bnb
                      << "  tokens=" << tokens_amount
                      << "  sl=" << pos.sl_price << " BNB/tok\n";
        }

        // ── Update current + peak price ───────────────────────────────────────
        if (price_bnb > 0.0) {
            pos.current_price = price_bnb;
            if (price_bnb > pos.peak_price) pos.peak_price = price_bnb;
        }

        // ── Arm trailing stop for trailing strategy ───────────────────────────
        if (cfg_.exit.strategy == "trailing" && !pos.trailing_armed && pos.entry_price > 0.0)
            pos = update_trailing_arm(pos, cfg_.exit);

        // ── KOL sell exit (overrides strategy) ───────────────────────────────
        if (is_sell && cfg_.exit.kol_sell_exit && cfg_.is_target(actor)) {
            sig = {true, 1.0, false,
                   "KOL sell detected (" + cfg_.target_name_for(actor) + ")"};
            return;
        }

        // ── Strategy exit check ───────────────────────────────────────────────
        if (pos.buy_confirmed && pos.entry_price > 0.0)
            sig = check_exit(pos, cfg_.exit);
    });

    if (sig.exit) enqueue_sell(token, sig);
}

// ── enqueue_sell ──────────────────────────────────────────────────────────────
void ExitManager::enqueue_sell(const std::string& token, const ExitSignal& sig) {
    {
        std::lock_guard<std::mutex> lk(sell_mtx_);
        sell_queue_.push({token, sig.fraction, sig.emergency, sig.reason});
    }
    sell_cv_.notify_one();
}

// ── run ───────────────────────────────────────────────────────────────────────
void ExitManager::run() {
    running_.store(true);
    std::cout << "[EXIT_MGR] Started (strategy=" << cfg_.exit.strategy << ")\n";

    while (running_.load()) {
        {
            std::unique_lock<std::mutex> lk(sell_mtx_);
            sell_cv_.wait_for(lk, std::chrono::seconds(1),
                              [this] { return !sell_queue_.empty() || !running_.load(); });
        }
        if (!running_.load()) break;

        tick_positions();
        drain_sell_queue();
    }
}

// ── tick_positions ────────────────────────────────────────────────────────────
// Check time-based exits (max_hold, time_decay). Called every ~1s.
void ExitManager::tick_positions() {
    auto all = positions_.open_positions();
    for (const auto& pos : all) {
        if (!pos.buy_confirmed || pos.entry_price <= 0.0) continue;

        ExitSignal sig;
        if (cfg_.exit.strategy == "time_decay") {
            sig = check_time_decay(pos, cfg_.exit);
        } else if (cfg_.exit.strategy == "progressive_ladder") {
            // max_hold timeout is checked inside check_progressive_ladder
            sig = check_progressive_ladder(pos, cfg_.exit);
        }

        if (sig.exit) enqueue_sell(pos.token, sig);
    }
}

// ── drain_sell_queue ──────────────────────────────────────────────────────────
void ExitManager::drain_sell_queue() {
    std::queue<SellRequest> local;
    {
        std::lock_guard<std::mutex> lk(sell_mtx_);
        std::swap(local, sell_queue_);
    }
    while (!local.empty()) {
        auto req = local.front(); local.pop();
        execute_sell(req.token, req.fraction, req.emergency, req.reason);
    }
}

// ── execute_sell ──────────────────────────────────────────────────────────────
void ExitManager::execute_sell(const std::string& token, double fraction,
                                bool emergency, const std::string& reason) {
    Position pos;
    if (!positions_.get_position(token, pos)) return;
    if (pos.closed) return;

    std::cout << "[EXIT_MGR] Signal: " << reason
              << "  token=" << token.substr(0, 12) << "..."
              << "  frac=" << fraction
              << "  remaining=" << pos.remaining_tokens << " wei\n";

    if (pos.remaining_tokens <= 0.0) {
        positions_.close(token);
        return;
    }

    // Clamp to prevent floating-point overshoot past remaining balance
    double sell_amount_wei = std::min(pos.remaining_tokens * fraction, pos.remaining_tokens);

    // Guard: skip tiny sells unless emergency
    if (!emergency) {
        double bnb_value = sell_amount_wei / 1e18 * pos.current_price;
        if (bnb_value < cfg_.exit.ladder.min_sell_value_bnb) {
            std::cout << "[EXIT_MGR] Skipping tiny sell (" << bnb_value
                      << " BNB < min " << cfg_.exit.ladder.min_sell_value_bnb << ")\n";
            if (fraction >= 1.0) positions_.close(token);
            return;
        }
    }

    if (cfg_.dry_run) {
        std::cout << "[EXIT_MGR][DRY RUN] Would sell " << sell_amount_wei
                  << " wei of " << token.substr(0, 12) << "...  reason=" << reason << "\n";
    } else {
        // Guard: sell template must be configured before attempting real sells
        if (!sell_engine_.builder_sell_ready()) {
            std::cerr << "[EXIT_MGR] Sell template not configured — "
                         "run decode_calldata.py on a sell tx and set exit.sell_template\n";
            return;
        }

        // Send ERC20 approve on first sell.
        // Persist approved=true immediately (under mutex) before sleeping to block
        // duplicate approves from a concurrent on_price call.
        if (!pos.approved) {
            try {
                sell_engine_.send_approve(token);
                positions_.modify_position(token, [](Position& p) { p.approved = true; });
                // Wait one BSC block (~3s) for approve to confirm
                std::this_thread::sleep_for(std::chrono::seconds(3));
            } catch (const std::exception& e) {
                std::cerr << "[EXIT_MGR] approve failed: " << e.what() << "\n";
                if (!emergency) return;
            }
        }

        bool sell_ok = false;
        try {
            auto result = sell_engine_.send_sell(token, sell_amount_wei);
            sell_ok = result.success;
        } catch (const std::exception& e) {
            std::cerr << "[EXIT_MGR] sell_engine error: " << e.what() << "\n";
        }

        if (sell_ok) {
            uint64_t now_ms = static_cast<uint64_t>(
                std::chrono::duration_cast<std::chrono::milliseconds>(
                    std::chrono::system_clock::now().time_since_epoch()).count());

            // Update sell-outcome fields atomically (no TOCTOU with on_price thread)
            positions_.modify_position(token, [&](Position& p) {
                p.remaining_tokens = std::max(0.0, p.remaining_tokens - sell_amount_wei);
                p.last_sell_ms     = now_ms;
                // Advance SL after TP for progressive_ladder
                if (cfg_.exit.strategy == "progressive_ladder" && fraction < 1.0)
                    p = advance_sl_after_tp(p, cfg_.exit);
            });
        }
    }

    // Re-read to check close condition (state may have changed in modify_position above)
    if (positions_.get_position(token, pos)) {
        if (fraction >= 1.0 ||
            (pos.original_tokens > 0.0 &&
             pos.remaining_tokens < pos.original_tokens * (cfg_.exit.ladder.min_remaining_pct / 100.0))) {
            positions_.close(token);
            std::cout << "[EXIT_MGR] Position closed  token=" << token.substr(0, 12) << "...\n";
        }
    }
}

} // namespace snipe
