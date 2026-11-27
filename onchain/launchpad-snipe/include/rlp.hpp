#pragma once
// Minimal RLP encoder for Ethereum legacy transactions.
// Only covers uint64 and byte-string encoding — sufficient for BSC tx signing.

#include <cstdint>
#include <vector>
#include <cstring>

namespace rlp {

using Bytes = std::vector<uint8_t>;

// Encode a big-endian uint64 as minimal bytes (no leading zeros).
inline Bytes from_uint64(uint64_t v) {
    if (v == 0) return {};
    Bytes out;
    while (v > 0) { out.push_back(static_cast<uint8_t>(v & 0xff)); v >>= 8; }
    // Reverse to big-endian
    for (size_t i = 0, j = out.size() - 1; i < j; ++i, --j) std::swap(out[i], out[j]);
    return out;
}

// Encode raw bytes as an RLP item.
inline Bytes encode_bytes(const Bytes& b) {
    Bytes out;
    if (b.size() == 1 && b[0] < 0x80) {
        // Single byte in [0x00, 0x7f] — direct encoding
        out = b;
    } else if (b.size() <= 55) {
        out.push_back(static_cast<uint8_t>(0x80 + b.size()));
        out.insert(out.end(), b.begin(), b.end());
    } else {
        // Long string: 0xb7 + len(len) + len + data
        Bytes len_bytes = from_uint64(b.size());
        out.push_back(static_cast<uint8_t>(0xb7 + len_bytes.size()));
        out.insert(out.end(), len_bytes.begin(), len_bytes.end());
        out.insert(out.end(), b.begin(), b.end());
    }
    return out;
}

// Encode a uint64 as an RLP item (big-endian minimal bytes).
inline Bytes encode_uint(uint64_t v) {
    return encode_bytes(from_uint64(v));
}

// Encode a 20-byte address (must be exactly 20 bytes).
inline Bytes encode_addr(const Bytes& addr) {
    return encode_bytes(addr);  // always 20 bytes → prefix 0x94
}

// Encode a list of pre-encoded RLP items.
inline Bytes encode_list(const std::vector<Bytes>& items) {
    Bytes payload;
    for (const auto& item : items)
        payload.insert(payload.end(), item.begin(), item.end());

    Bytes out;
    if (payload.size() <= 55) {
        out.push_back(static_cast<uint8_t>(0xc0 + payload.size()));
    } else {
        Bytes len_bytes = from_uint64(payload.size());
        out.push_back(static_cast<uint8_t>(0xf7 + len_bytes.size()));
        out.insert(out.end(), len_bytes.begin(), len_bytes.end());
    }
    out.insert(out.end(), payload.begin(), payload.end());
    return out;
}

// Decode a hex string (with or without 0x) into bytes.
inline Bytes from_hex(const std::string& hex) {
    const char* h = hex.c_str();
    size_t      n = hex.size();
    if (n >= 2 && h[0] == '0' && (h[1] == 'x' || h[1] == 'X')) { h += 2; n -= 2; }
    Bytes out;
    out.reserve(n / 2);
    for (size_t i = 0; i + 1 < n; i += 2) {
        auto nibble = [](char c) -> uint8_t {
            if (c >= '0' && c <= '9') return c - '0';
            if (c >= 'a' && c <= 'f') return 10 + c - 'a';
            if (c >= 'A' && c <= 'F') return 10 + c - 'A';
            return 0;
        };
        out.push_back((nibble(h[i]) << 4) | nibble(h[i+1]));
    }
    return out;
}

// Encode bytes as lowercase hex string with 0x prefix.
inline std::string to_hex(const Bytes& b) {
    static const char* HEX = "0123456789abcdef";
    std::string r = "0x";
    r.reserve(2 + b.size() * 2);
    for (auto x : b) { r += HEX[x >> 4]; r += HEX[x & 0xf]; }
    return r;
}

} // namespace rlp
