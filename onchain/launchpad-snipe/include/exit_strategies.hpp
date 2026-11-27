#pragma once
#include "config.hpp"
#include "position_manager.hpp"

#include <string>
#include <chrono>

namespace snipe {

struct ExitSignal {
    bool        exit      = false;
    double      fraction  = 1.0;    // fraction of remaining_tokens to sell (0.0–1.0)
    bool        emergency = false;  // hard SL — send immediately regardless of min_value
    std::string reason;
};

// ── Helpers ───────────────────────────────────────────────────────────────────

inline double pct_from_entry(const Position& pos) {
    if (pos.entry_price <= 0.0) return 0.0;
    return (pos.current_price - pos.entry_price) / pos.entry_price * 100.0;
}

inline uint64_t now_ms_exit() {
    // Must use system_clock: entry_time_ms is set with system_clock in main_sniper.cpp.
    // steady_clock epoch is undefined (boot time on Linux) — comparing with UNIX-epoch
    // timestamps produces a massive wrong value that immediately triggers max_hold_sec.
    return static_cast<uint64_t>(
        std::chrono::duration_cast<std::chrono::milliseconds>(
            std::chrono::system_clock::now().time_since_epoch()).count());
}

// ── progressive_ladder ────────────────────────────────────────────────────────
// Advancing SL:
//   before any TP → sl = entry × (1 + sl_pct/100)
//   after level 1 → sl = entry (break-even)
//   after level 2 → sl = entry × 1.50 (locked), trailing stop armed
inline ExitSignal check_progressive_ladder(const Position& pos, const ExitConfig& cfg) {
    if (pos.entry_price <= 0.0 || pos.remaining_tokens <= 0.0) return {};

    const auto& lad = cfg.ladder;

    // Hard SL
    if (pos.current_price <= pos.sl_price && pos.sl_price > 0.0)
        return {true, 1.0, true, "hard SL at " + std::to_string(pct_from_entry(pos)) + "%"};

    // Trailing stop (armed after level 2)
    if (pos.trailing_armed && pos.peak_price > 0.0) {
        double trail_floor = pos.peak_price * (1.0 - lad.trail_pct / 100.0);
        if (pos.current_price <= trail_floor)
            return {true, 1.0, false, "trailing stop (peak=" +
                    std::to_string(pos.peak_price) + " BNB/tok)"};
    }

    // Max hold time-out
    if (lad.max_hold_sec > 0 && pos.entry_time_ms > 0) {
        uint64_t age_ms = now_ms_exit() - pos.entry_time_ms;
        if (age_ms >= lad.max_hold_sec * 1000ULL)
            return {true, 1.0, false, "max_hold timeout (" +
                    std::to_string(lad.max_hold_sec) + "s)"};
    }

    // Min remaining guard
    if (pos.original_tokens > 0.0 &&
        pos.remaining_tokens < pos.original_tokens * (lad.min_remaining_pct / 100.0))
        return {true, 1.0, false, "min_remaining_pct reached"};

    // TP level check — find the next level to trigger
    int   levels_hit  = pos.levels_hit;
    int   n_initial   = static_cast<int>(lad.levels.size());
    double current_pct = pct_from_entry(pos);

    if (levels_hit < n_initial) {
        // Still in initial defined levels
        double trigger_pct = lad.levels[levels_hit].trigger_pct;
        if (current_pct >= trigger_pct) {
            // Sell sell_pct% of original tokens
            double sell_tokens = pos.original_tokens * (lad.levels[levels_hit].sell_pct / 100.0);
            double frac = (pos.remaining_tokens > 0.0)
                        ? std::min(1.0, sell_tokens / pos.remaining_tokens) : 1.0;
            return {true, frac, false,
                    "TP level " + std::to_string(levels_hit + 1) +
                    " (+" + std::to_string(trigger_pct) + "%)"};
        }
    } else {
        // Continuation levels: last_trigger + n * step
        int continuation_n = levels_hit - n_initial + 1;
        double last_trigger = n_initial > 0 ? lad.levels.back().trigger_pct : 0.0;
        double next_trigger = last_trigger + continuation_n * lad.continuation_step_pct;

        if (current_pct >= next_trigger) {
            double sell_tokens = pos.original_tokens * (lad.continuation_sell_pct / 100.0);
            double frac = (pos.remaining_tokens > 0.0)
                        ? std::min(1.0, sell_tokens / pos.remaining_tokens) : 1.0;
            return {true, frac, false,
                    "continuation +" + std::to_string(next_trigger) + "%"};
        }
    }

    return {};
}

// Called by ExitManager after a TP sell executes to advance the SL.
// Returns the updated position (caller must store it back).
inline Position advance_sl_after_tp(Position pos, const ExitConfig& cfg) {
    const auto& lad = cfg.ladder;
    pos.levels_hit++;

    if (pos.levels_hit == 1 && lad.sl_to_breakeven) {
        // After level 1: SL → entry (break-even)
        pos.sl_price = pos.entry_price;
    }
    if (pos.levels_hit == 2 && lad.sl_to_first_tp) {
        // After level 2: SL → entry × 1.50, arm trailing stop
        double first_tp_price = pos.entry_price *
            (1.0 + (lad.levels.empty() ? 50.0 : lad.levels[0].trigger_pct) / 100.0);
        pos.sl_price       = first_tp_price;
        pos.trailing_armed = true;
    }
    return pos;
}

// ── simple ────────────────────────────────────────────────────────────────────
inline ExitSignal check_simple(const Position& pos, const ExitConfig& cfg) {
    if (pos.entry_price <= 0.0) return {};
    double pct = pct_from_entry(pos);
    if (pct >= cfg.simple.tp_pct)
        return {true, 1.0, false, "simple TP +" + std::to_string(cfg.simple.tp_pct) + "%"};
    if (pct <= cfg.simple.sl_pct)
        return {true, 1.0, true, "simple SL " + std::to_string(cfg.simple.sl_pct) + "%"};
    return {};
}

// ── trailing ─────────────────────────────────────────────────────────────────
inline ExitSignal check_trailing(const Position& pos, const ExitConfig& cfg) {
    if (pos.entry_price <= 0.0) return {};
    double pct = pct_from_entry(pos);

    // Hard SL before trailing arms
    if (!pos.trailing_armed && pct <= cfg.trailing.sl_pct)
        return {true, 1.0, true, "trailing hard SL"};

    if (pos.trailing_armed && pos.peak_price > 0.0) {
        double floor = pos.peak_price * (1.0 - cfg.trailing.trail_pct / 100.0);
        if (pos.current_price <= floor)
            return {true, 1.0, false, "trailing stop fired"};
    }
    return {};
}

// Called each tick to arm trailing stop when arm_pct reached.
inline Position update_trailing_arm(Position pos, const ExitConfig& cfg) {
    if (!pos.trailing_armed && pos.entry_price > 0.0) {
        double pct = pct_from_entry(pos);
        if (pct >= cfg.trailing.arm_pct) pos.trailing_armed = true;
    }
    return pos;
}

// ── time_decay ────────────────────────────────────────────────────────────────
inline ExitSignal check_time_decay(const Position& pos, const ExitConfig& cfg) {
    if (pos.entry_price <= 0.0 || pos.original_tokens <= 0.0) return {};
    const auto& td = cfg.time_decay;

    // Hard SL
    if (pct_from_entry(pos) <= td.sl_pct)
        return {true, 1.0, true, "time_decay SL"};

    // Interval sell
    uint64_t now = now_ms_exit();
    uint64_t ref = pos.last_sell_ms > 0 ? pos.last_sell_ms : pos.entry_time_ms;
    if (now - ref >= td.interval_sec * 1000ULL) {
        double sell_tokens = pos.original_tokens * (td.sell_pct / 100.0);
        double frac = (pos.remaining_tokens > 0.0)
                    ? std::min(1.0, sell_tokens / pos.remaining_tokens) : 1.0;
        return {true, frac, false, "time_decay interval"};
    }
    return {};
}

// ── Dispatcher ────────────────────────────────────────────────────────────────
inline ExitSignal check_exit(const Position& pos, const ExitConfig& cfg) {
    if      (cfg.strategy == "simple")              return check_simple(pos, cfg);
    else if (cfg.strategy == "trailing")            return check_trailing(pos, cfg);
    else if (cfg.strategy == "time_decay")          return check_time_decay(pos, cfg);
    else                                            return check_progressive_ladder(pos, cfg);
}

} // namespace snipe
