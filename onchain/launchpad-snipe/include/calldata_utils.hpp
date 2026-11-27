#pragma once
// Pure calldata parsing — no Boost/WSS dependency, fully testable.
// Used by MempoolListener for BUY/SELL classification and token address scanning.

#include "hex_utils.hpp"

#include <string>

namespace snipe {

// WBNB on BSC (lowercase, no 0x prefix)
static constexpr const char* WBNB_ADDR = "bb4cdb9cbd36b01bd1cbaebf2de08d9173bc095c";

// swap() selector on the four.meme aggregator (all KOLs route via GMGN → 4meme)
static constexpr const char* SWAP_SELECTOR_4MEME = "0x4d819a2a";

// Classify swap direction by comparing WBNB and token word positions in calldata.
//   value > 0      → BUY (native BNB sent)
//   value = 0, WBNB before token in calldata words → BUY (WBNB→token)
//   value = 0, token before WBNB in calldata words → SELL (token→WBNB)
//   neither found  → UNKNOWN
inline std::string classify_direction(const std::string& input,
                                      const std::string& token,
                                      const std::string& value_hex) {
    // Non-zero msg.value = native BNB → definitely a buy
    try {
        if (std::stoull(value_hex, nullptr, 16) > 0) return "BUY";
    } catch (...) {}

    // value = 0: scan calldata word-by-word, find WBNB and token positions
    auto token_lc = hex::lowercase(token.size() > 2 ? token.substr(2) : token);

    int wbnb_idx = -1, token_idx = -1;
    size_t offset = 10;  // skip "0x" (2) + selector (8)
    int wi = 0;
    while (offset + 64 <= input.size()) {
        auto word = hex::lowercase(std::string(input, offset + 24, 40));  // lower 20 bytes
        if (wbnb_idx  < 0 && word == WBNB_ADDR) wbnb_idx  = wi;
        if (token_idx < 0 && word == token_lc)  token_idx = wi;
        offset += 64;
        ++wi;
    }

    if (wbnb_idx < 0 || token_idx < 0) return "UNKNOWN";
    return (wbnb_idx < token_idx) ? "BUY" : "SELL";
}

// Scan all 32-byte ABI words in calldata for an address matching the predicate.
// Returns "0x" + matched address (lowercase), or "" if nothing found.
// Predicate: bool(const std::string& addr_with_0x)
template<typename Predicate>
inline std::string scan_calldata_for_watched(const std::string& input, Predicate&& is_watched) {
    if (input.size() < 10) return "";
    size_t offset = 10;  // skip "0x" (2) + selector (8)
    while (offset + 64 <= input.size()) {
        auto candidate = "0x" + hex::lowercase(std::string(input, offset + 24, 40));
        if (is_watched(candidate)) return candidate;
        offset += 64;
    }
    return "";
}

}  // namespace snipe
