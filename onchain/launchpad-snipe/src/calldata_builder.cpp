#include "calldata_builder.hpp"
#include "hex_utils.hpp"

#include <stdexcept>
#include <cstdio>
#include <cmath>

namespace snipe {

// ── Internal: parse hex template into selector + words ───────────────────────
std::vector<std::string> CalldataBuilder::parse_template(const std::string& hex_template,
                                                          std::string& selector_out) {
    const char* h = hex_template.c_str();
    size_t      n = hex_template.size();
    if (n >= 2 && h[0] == '0' && (h[1] == 'x' || h[1] == 'X')) { h += 2; n -= 2; }
    if (n < 8) throw std::runtime_error("CalldataBuilder: template too short");

    selector_out = hex::lowercase(std::string(h, 8));
    h += 8; n -= 8;

    if (n % 64 != 0) throw std::runtime_error("CalldataBuilder: template not word-aligned");

    std::vector<std::string> words;
    words.reserve(n / 64);
    for (size_t i = 0; i < n; i += 64)
        words.push_back(hex::lowercase(std::string(h + i, 64)));
    return words;
}

// ── Constructor ───────────────────────────────────────────────────────────────
CalldataBuilder::CalldataBuilder(const std::string& hex_template, int token_word_index)
    : token_idx_(token_word_index) {
    words_ = parse_template(hex_template, selector_);
    if (token_idx_ < 0 || token_idx_ >= static_cast<int>(words_.size()))
        throw std::runtime_error("CalldataBuilder: token_word_index out of range");
    ready_ = true;
}

// ── set_sell_template ─────────────────────────────────────────────────────────
void CalldataBuilder::set_sell_template(const std::string& hex_template,
                                         int sell_token_word, int sell_amount_word) {
    sell_words_ = parse_template(hex_template, sell_selector_);
    int sz = static_cast<int>(sell_words_.size());
    if (sell_token_word  < 0 || sell_token_word  >= sz)
        throw std::runtime_error("CalldataBuilder: sell_token_word out of range");
    if (sell_amount_word < 0 || sell_amount_word >= sz)
        throw std::runtime_error("CalldataBuilder: sell_amount_word out of range");
    sell_token_idx_  = sell_token_word;
    sell_amount_idx_ = sell_amount_word;
    sell_ready_      = true;
}

// ── build_buy ─────────────────────────────────────────────────────────────────
std::string CalldataBuilder::build_buy(const std::string& token_addr) const {
    if (!ready_) throw std::runtime_error("CalldataBuilder: not initialised");

    std::string addr = hex::lowercase(token_addr);
    if (addr.size() >= 2 && addr[0] == '0' && addr[1] == 'x') addr = addr.substr(2);
    if (addr.size() != 40) throw std::runtime_error("CalldataBuilder: token addr must be 40 hex chars");

    std::string word = std::string(24, '0') + addr;

    std::string out = "0x" + selector_;
    for (int i = 0; i < static_cast<int>(words_.size()); ++i)
        out += (i == token_idx_) ? word : words_[i];
    return out;
}

// ── make_amount_word ──────────────────────────────────────────────────────────
// Converts a raw token-wei value (double) into a 64-char uint256 hex word.
// Values up to 2^128 are handled precisely via __uint128_t.
std::string CalldataBuilder::make_amount_word(double amount_wei) {
    if (amount_wei <= 0.0) return std::string(64, '0');
    auto u  = static_cast<unsigned __int128>(amount_wei);
    auto hi = static_cast<uint64_t>(u >> 64);
    auto lo = static_cast<uint64_t>(u);
    char buf[65];
    // 32 zero chars (upper 128 bits) + 16 chars hi + 16 chars lo
    snprintf(buf, sizeof(buf), "%032x%016llx%016llx",
             0u, (unsigned long long)hi, (unsigned long long)lo);
    return std::string(buf, 64);
}

// ── build_sell ────────────────────────────────────────────────────────────────
// amount_wei: raw token-wei value (from remaining_tokens, already in wei units).
std::string CalldataBuilder::build_sell(const std::string& token_addr,
                                         double amount_wei) const {
    if (!sell_ready_) throw std::runtime_error("CalldataBuilder: sell template not set");

    std::string addr = hex::lowercase(token_addr);
    if (addr.size() >= 2 && addr[0] == '0' && addr[1] == 'x') addr = addr.substr(2);
    if (addr.size() != 40) throw std::runtime_error("CalldataBuilder: token addr must be 40 hex chars");

    std::string token_word  = std::string(24, '0') + addr;
    std::string amount_word = make_amount_word(amount_wei);

    std::string out = "0x" + sell_selector_;
    for (int i = 0; i < static_cast<int>(sell_words_.size()); ++i) {
        if      (i == sell_token_idx_)  out += token_word;
        else if (i == sell_amount_idx_) out += amount_word;
        else                            out += sell_words_[i];
    }
    return out;
}

} // namespace snipe
