#include "token_registry.hpp"
#include "hex_utils.hpp"

#include <iostream>
#include <mutex>
#include <vector>

namespace snipe {

uint64_t TokenRegistry::now_ms() {
    return static_cast<uint64_t>(
        std::chrono::duration_cast<std::chrono::milliseconds>(
            std::chrono::system_clock::now().time_since_epoch()
        ).count()
    );
}

void TokenRegistry::add(const std::string& token, const std::string& dev,
                        const std::string& dev_name, int dev_rank) {
    auto tok    = hex::lowercase(token);
    auto dev_lc = hex::lowercase(dev);

    std::unique_lock lock(mtx_);
    if (tokens_.count(tok)) return;   // already watching

    TokenEntry e;
    e.token_address  = tok;
    e.dev_address    = dev_lc;
    e.dev_name       = dev_name;
    e.dev_rank       = dev_rank;
    e.create_time_ms = now_ms();

    tokens_[tok] = e;
    count_.fetch_add(1, std::memory_order_relaxed);

    std::cout << "[REGISTRY] +token " << tok.substr(0, 12) << "..."
              << "  dev=" << dev_name << "(#" << dev_rank << ")"
              << "  watching\n";
}

bool TokenRegistry::is_watching(const std::string& token) const {
    auto tok = hex::lowercase(token);
    std::shared_lock lock(mtx_);
    return tokens_.count(tok) > 0;
}

bool TokenRegistry::get_entry(const std::string& token, TokenEntry& out) const {
    auto tok = hex::lowercase(token);
    std::shared_lock lock(mtx_);
    auto it = tokens_.find(tok);
    if (it == tokens_.end()) return false;
    out = it->second;
    return true;
}

void TokenRegistry::expire_old(uint64_t watch_ms) {
    uint64_t now = now_ms();

    // Collect expired keys first (avoid mutating map while iterating under shared lock)
    std::vector<std::string> expired;
    {
        std::shared_lock lock(mtx_);
        for (const auto& [addr, e] : tokens_) {
            if (now - e.create_time_ms > watch_ms)
                expired.push_back(addr);
        }
    }

    if (expired.empty()) return;

    std::unique_lock lock(mtx_);
    for (const auto& addr : expired) {
        auto it = tokens_.find(addr);
        if (it == tokens_.end()) continue;  // already removed by concurrent expire
        std::cout << "[REGISTRY] -token " << addr.substr(0, 12) << "..."
                  << "  dev=" << it->second.dev_name
                  << "  expired after " << watch_ms / 1000 << "s\n";
        tokens_.erase(it);
        count_.fetch_sub(1, std::memory_order_relaxed);
    }
}

size_t TokenRegistry::watching_count() const {
    return count_.load(std::memory_order_relaxed);
}

void TokenRegistry::clear() {
    std::unique_lock lock(mtx_);
    tokens_.clear();
    count_.store(0, std::memory_order_relaxed);
}

}  // namespace snipe
