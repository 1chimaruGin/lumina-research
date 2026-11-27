#include "position_manager.hpp"

#include <algorithm>
#include <chrono>

namespace snipe {

uint32_t PositionManager::utc_day() {
    auto now = std::chrono::system_clock::now();
    auto epoch_s = std::chrono::duration_cast<std::chrono::seconds>(
                       now.time_since_epoch()).count();
    return static_cast<uint32_t>(epoch_s / 86400);
}

bool PositionManager::is_open(const std::string& token) const {
    std::lock_guard<std::mutex> lock(mtx_);
    auto it = open_positions_.find(token);
    return it != open_positions_.end() && !it->second.closed;
}

void PositionManager::open(const Position& p) {
    std::lock_guard<std::mutex> lock(mtx_);
    open_positions_[p.token] = p;
    daily_spent_ += p.size_bnb;
}

bool PositionManager::get_position(const std::string& token, Position& out) const {
    std::lock_guard<std::mutex> lock(mtx_);
    auto it = open_positions_.find(token);
    if (it == open_positions_.end()) return false;
    out = it->second;
    return true;
}

void PositionManager::update_position(const Position& p) {
    std::lock_guard<std::mutex> lock(mtx_);
    auto it = open_positions_.find(p.token);
    if (it != open_positions_.end()) it->second = p;
}

void PositionManager::close(const std::string& token) {
    std::lock_guard<std::mutex> lock(mtx_);
    auto it = open_positions_.find(token);
    if (it != open_positions_.end()) it->second.closed = true;
}

std::vector<Position> PositionManager::open_positions() const {
    std::lock_guard<std::mutex> lock(mtx_);
    std::vector<Position> out;
    for (const auto& [tok, pos] : open_positions_)
        if (!pos.closed) out.push_back(pos);
    return out;
}

int PositionManager::record_kol_hit(const std::string& token, const std::string& kol_name) {
    std::lock_guard<std::mutex> lock(mtx_);
    auto& hits = kol_hits_[token];
    // Deduplicate: same KOL can only count once per token
    if (std::find(hits.begin(), hits.end(), kol_name) == hits.end())
        hits.push_back(kol_name);
    return static_cast<int>(hits.size());
}

int PositionManager::kol_hit_count(const std::string& token) const {
    std::lock_guard<std::mutex> lock(mtx_);
    auto it = kol_hits_.find(token);
    return it == kol_hits_.end() ? 0 : static_cast<int>(it->second.size());
}

double PositionManager::daily_spent_bnb() const {
    std::lock_guard<std::mutex> lock(mtx_);
    return daily_spent_;
}

void PositionManager::add_spent(double bnb) {
    std::lock_guard<std::mutex> lock(mtx_);
    daily_spent_ += bnb;
}

void PositionManager::reset_daily_if_new_day() {
    uint32_t today = utc_day();
    std::lock_guard<std::mutex> lock(mtx_);
    if (current_day_ == 0) {
        current_day_ = today;
        return;
    }
    if (today != current_day_) {
        daily_spent_ = 0.0;
        current_day_ = today;
    }
}

} // namespace snipe
