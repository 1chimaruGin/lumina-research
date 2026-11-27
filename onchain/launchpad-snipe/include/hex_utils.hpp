#pragma once

#include "types.hpp"
#include <string_view>
#include <string>

namespace snipe::hex {

constexpr uint8_t HEX_TABLE[256] = {
    255,255,255,255,255,255,255,255,255,255,255,255,255,255,255,255,
    255,255,255,255,255,255,255,255,255,255,255,255,255,255,255,255,
    255,255,255,255,255,255,255,255,255,255,255,255,255,255,255,255,
      0,  1,  2,  3,  4,  5,  6,  7,  8,  9,255,255,255,255,255,255,
    255, 10, 11, 12, 13, 14, 15,255,255,255,255,255,255,255,255,255,
    255,255,255,255,255,255,255,255,255,255,255,255,255,255,255,255,
    255, 10, 11, 12, 13, 14, 15,255,255,255,255,255,255,255,255,255,
    255,255,255,255,255,255,255,255,255,255,255,255,255,255,255,255,
    255,255,255,255,255,255,255,255,255,255,255,255,255,255,255,255,
    255,255,255,255,255,255,255,255,255,255,255,255,255,255,255,255,
    255,255,255,255,255,255,255,255,255,255,255,255,255,255,255,255,
    255,255,255,255,255,255,255,255,255,255,255,255,255,255,255,255,
    255,255,255,255,255,255,255,255,255,255,255,255,255,255,255,255,
    255,255,255,255,255,255,255,255,255,255,255,255,255,255,255,255,
    255,255,255,255,255,255,255,255,255,255,255,255,255,255,255,255,
    255,255,255,255,255,255,255,255,255,255,255,255,255,255,255,255,
};
constexpr char HEX_CHARS[] = "0123456789abcdef";

inline uint8_t decode_byte(char hi, char lo) noexcept {
    return (HEX_TABLE[static_cast<uint8_t>(hi)] << 4) |
            HEX_TABLE[static_cast<uint8_t>(lo)];
}

inline std::string_view strip_0x(std::string_view s) noexcept {
    if (s.size() >= 2 && s[0] == '0' && (s[1] == 'x' || s[1] == 'X'))
        return s.substr(2);
    return s;
}

inline bool decode_address(std::string_view hex_str, Address& out) noexcept {
    auto h = strip_0x(hex_str);
    if (h.size() < 40) return false;
    if (h.size() == 64) h = h.substr(24);
    for (int i = 0; i < 20; ++i)
        out.data[i] = decode_byte(h[i*2], h[i*2+1]);
    return true;
}

inline bool decode_uint256(std::string_view hex_str, Uint256& out) noexcept {
    auto h = strip_0x(hex_str);
    if (h.size() > 64) return false;
    out = Uint256{};
    int offset = 64 - static_cast<int>(h.size());
    for (size_t i = 0; i < h.size(); i += 2) {
        int byte_idx = (offset + static_cast<int>(i)) / 2;
        if (byte_idx >= 0 && byte_idx < 32)
            out.data[byte_idx] = decode_byte(h[i], h[i+1]);
    }
    return true;
}

inline std::string encode_address(const Address& addr) {
    std::string r;
    r.reserve(42);
    r += "0x";
    for (auto b : addr.data) { r += HEX_CHARS[b >> 4]; r += HEX_CHARS[b & 0x0f]; }
    return r;
}

inline std::string encode_uint256(const Uint256& v) {
    std::string r = "0x";
    bool leading = true;
    for (auto b : v.data) {
        if (leading && b == 0) continue;
        leading = false;
        r += HEX_CHARS[b >> 4]; r += HEX_CHARS[b & 0x0f];
    }
    if (leading) r += '0';
    return r;
}

inline std::string encode_bytes(const uint8_t* data, size_t len) {
    std::string r;
    r.reserve(2 + len * 2);
    r += "0x";
    for (size_t i = 0; i < len; ++i) {
        r += HEX_CHARS[data[i] >> 4]; r += HEX_CHARS[data[i] & 0x0f];
    }
    return r;
}

// Lowercase a hex address string in-place
inline std::string lowercase(std::string s) {
    for (auto& c : s) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
    return s;
}

// Convert __uint128_t to decimal string
inline std::string uint128_to_decimal(__uint128_t val) {
    if (val == 0) return "0";
    char buf[40];
    int pos = 39;
    buf[pos] = '\0';
    while (val > 0) {
        buf[--pos] = '0' + static_cast<char>(val % 10);
        val /= 10;
    }
    return &buf[pos];
}

// Convert a hex string (with or without 0x) to a decimal string via __uint128_t.
// Values exceeding 128 bits are silently truncated (acceptable for BNB wei amounts).
inline std::string hex_to_decimal(std::string_view hex_str) {
    auto h = strip_0x(hex_str);
    __uint128_t val = 0;
    for (auto c : h)
        val = (val << 4) | HEX_TABLE[static_cast<uint8_t>(c)];
    return uint128_to_decimal(val);
}

}  // namespace snipe::hex
