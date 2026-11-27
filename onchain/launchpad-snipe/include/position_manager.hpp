#pragma once
#include <string>
#include <unordered_map>
#include <vector>
#include <mutex>
#include <cstdint>
#include <ctime>

namespace snipe {

struct Position {
    // ── Buy identity ──────────────────────────────────────────────────────────
    std::string token;
    std::string mode;       // "front_run" | "fast_copy" | "copy"
    std::string tx_hash;
    double      size_bnb      = 0.0;
    double      gas_gwei      = 0.0;
    uint64_t    entry_time_ms = 0;

    // ── Exit price tracking ───────────────────────────────────────────────────
    double   entry_price    = 0.0;  // BNB/token at first post-buy event
    double   current_price  = 0.0;  // latest price from WSS events
    double   peak_price     = 0.0;  // highest price seen since entry
    double   sl_price       = 0.0;  // current stop-loss price level

    // ── Token balance ─────────────────────────────────────────────────────────
    double   original_tokens = 0.0; // tokens received at buy (from TokenPurchase event)
    double   remaining_tokens = 0.0;// tokens still held

    // ── Ladder state ──────────────────────────────────────────────────────────
    int      levels_hit      = 0;   // TP levels triggered so far
    bool     trailing_armed  = false;
    uint64_t last_sell_ms    = 0;   // last sell tx timestamp (ms)

    // ── Lifecycle ─────────────────────────────────────────────────────────────
    bool     approved        = false; // ERC20 approve sent
    bool     buy_confirmed   = false; // set when first TokenPurchase event seen (our address)
    bool     closed          = false; // fully exited
};

class PositionManager {
public:
    PositionManager() = default;

    // Returns true if we already have an open (non-closed) position on this token.
    bool is_open(const std::string& token) const;

    // Record an open position and add size to daily spend.
    void open(const Position& p);

    // Get a snapshot of the position. Returns false if not found.
    bool get_position(const std::string& token, Position& out) const;

    // Store updated position state back (must already be open).
    void update_position(const Position& p);

    // Apply a lambda to a position atomically under the mutex.
    // Eliminates TOCTOU between get_position + update_position patterns.
    // fn: void(Position&) — modifies the position in-place.
    template <typename Fn>
    void modify_position(const std::string& token, Fn&& fn) {
        std::lock_guard<std::mutex> lock(mtx_);
        auto it = open_positions_.find(token);
        if (it != open_positions_.end() && !it->second.closed)
            fn(it->second);
    }

    // Remove position (fully exited).
    void close(const std::string& token);

    // Get all open positions for time-based checks.
    std::vector<Position> open_positions() const;

    // Multi-KOL tracking — record that kol_name bought token.
    // Returns the new hit count. Idempotent per KOL per token.
    int record_kol_hit(const std::string& token, const std::string& kol_name);

    // Number of distinct KOLs seen buying this token.
    int kol_hit_count(const std::string& token) const;

    // Daily budget tracking.
    double daily_spent_bnb() const;
    void   add_spent(double bnb);

    // Call once per signal: resets daily counter if UTC day has rolled over.
    void reset_daily_if_new_day();

private:
    mutable std::mutex mtx_;
    std::unordered_map<std::string, Position>               open_positions_;
    std::unordered_map<std::string, std::vector<std::string>> kol_hits_;
    double   daily_spent_{0.0};
    uint32_t current_day_{0};

    static uint32_t utc_day();
};

} // namespace snipe
