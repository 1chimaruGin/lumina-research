#pragma once

#include <string>
#include <unordered_map>
#include <shared_mutex>
#include <atomic>
#include <cstdint>
#include <chrono>
#include <vector>

namespace snipe {

struct TokenEntry {
    std::string token_address;
    std::string dev_address;
    std::string dev_name;
    int         dev_rank       = 0;
    uint64_t    create_time_ms = 0;   // wall-clock ms when TOKEN_CREATE log was received
};

class TokenRegistry {
public:
    TokenRegistry() = default;
    ~TokenRegistry() = default;

    TokenRegistry(const TokenRegistry&) = delete;
    TokenRegistry& operator=(const TokenRegistry&) = delete;

    // Register a newly created token from a magnetic dev.
    // No-op if already watching this token.
    void add(const std::string& token, const std::string& dev,
             const std::string& dev_name, int dev_rank);

    // Returns true if token is currently in the watch window.
    bool is_watching(const std::string& token) const;

    // Fill out with token's entry. Returns false if not watching.
    bool get_entry(const std::string& token, TokenEntry& out) const;

    // Remove tokens older than watch_ms. Erases them from the map.
    void expire_old(uint64_t watch_ms);

    // O(1) — backed by atomic counter.
    size_t watching_count() const;

    void clear();

private:
    mutable std::shared_mutex mtx_;
    std::unordered_map<std::string, TokenEntry> tokens_;
    std::atomic<size_t> count_{0};   // mirrors tokens_.size() — O(1) watching_count()

    static uint64_t now_ms();
};

}  // namespace snipe
