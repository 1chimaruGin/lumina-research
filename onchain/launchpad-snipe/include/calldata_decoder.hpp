#pragma once

#include "hex_utils.hpp"
#include <string>

namespace snipe {

// buyTokenAMAP(uint256 origin, address token, uint256 funds, uint256 minAmount)
// Selector: 0x8a65d34e
// Layout:
//   bytes 0-3:   selector (4 bytes = 8 hex chars)
//   bytes 4-35:  origin (32 bytes = 64 hex chars)
//   bytes 36-67: token (32 bytes, address in lower 20 bytes = 40 hex chars)
//   bytes 68-99: funds (32 bytes)
//   bytes 100-131: minAmount (32 bytes)

static constexpr char BUY_TOKEN_AMAP_SELECTOR[] = "8a65d34e";

inline bool is_buy_token_amap(const std::string& input) {
    auto data = hex::strip_0x(input);
    if (data.size() < 8) return false;
    return data.substr(0, 8) == BUY_TOKEN_AMAP_SELECTOR;
}

inline std::string extract_token_from_calldata(const std::string& input) {
    auto data = hex::strip_0x(input);

    // Minimum: 4 (selector) + 32 (origin) + 32 (token) = 68 bytes = 136 hex chars
    if (data.size() < 136) return "";

    if (data.substr(0, 8) != BUY_TOKEN_AMAP_SELECTOR) return "";

    // Token is 2nd param:
    //   offset = 4 bytes (selector) + 32 bytes (origin) = 36 bytes = 72 hex chars
    // Address is lower 20 bytes of 32-byte word:
    //   skip 12 bytes padding = 24 hex chars
    // Read 20 bytes = 40 hex chars

    std::string token_hex(data.substr(72 + 24, 40));
    return "0x" + hex::lowercase(token_hex);
}

inline uint64_t extract_funds_from_calldata(const std::string& input) {
    auto data = hex::strip_0x(input);

    // Minimum for funds: 4 + 32 + 32 + 32 = 100 bytes = 200 hex chars
    if (data.size() < 200) return 0;

    if (data.substr(0, 8) != BUY_TOKEN_AMAP_SELECTOR) return 0;

    // Funds is 3rd param:
    //   offset = 4 + 32 + 32 = 68 bytes = 136 hex chars
    // We take the lower 8 bytes (16 hex chars) to fit in uint64_t
    // For most reasonable trade sizes this is enough

    std::string funds_hex(data.substr(136, 64));

    // Parse as 256-bit, but return lower 64-bits
    // For safety, just take the last 16 chars (8 bytes = 64 bits)
    if (funds_hex.size() > 16) {
        funds_hex = funds_hex.substr(funds_hex.size() - 16);
    }

    try {
        return std::stoull(funds_hex, nullptr, 16);
    } catch (...) {
        return 0;
    }
}

}  // namespace snipe
