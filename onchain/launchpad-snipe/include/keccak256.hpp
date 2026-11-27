#pragma once
// keccak256 — standalone header-only implementation (no OpenSSL SHA3 — different padding).
// Used only by tx_signer.cpp for Ethereum transaction hashing.

#include <array>
#include <cstdint>
#include <cstring>
#include <string>
#include <vector>

namespace keccak {

namespace detail {

static const uint64_t RC[24] = {
    0x0000000000000001ULL, 0x0000000000008082ULL, 0x800000000000808aULL,
    0x8000000080008000ULL, 0x000000000000808bULL, 0x0000000080000001ULL,
    0x8000000080008081ULL, 0x8000000000008009ULL, 0x000000000000008aULL,
    0x0000000000000088ULL, 0x0000000080008009ULL, 0x000000008000000aULL,
    0x000000008000808bULL, 0x800000000000008bULL, 0x8000000000008089ULL,
    0x8000000000008003ULL, 0x8000000000008002ULL, 0x8000000000000080ULL,
    0x000000000000800aULL, 0x800000008000000aULL, 0x8000000080008081ULL,
    0x8000000000008080ULL, 0x0000000080000001ULL, 0x8000000080008008ULL,
};

static const int RHO[24] = {
     1,  3,  6, 10, 15, 21, 28, 36, 45, 55,  2, 14,
    27, 41, 56,  8, 25, 43, 62, 18, 39, 61, 20, 44,
};

static const int PI[24] = {
    10,  7, 11, 17, 18,  3,  5, 16,  8, 21, 24,  4,
    15, 23, 19, 13, 12,  2, 20, 14, 22,  9,  6,  1,
};

inline uint64_t rotl64(uint64_t x, int n) {
    return (x << n) | (x >> (64 - n));
}

inline void keccak_f(uint64_t s[25]) {
    for (int r = 0; r < 24; ++r) {
        // Theta
        uint64_t c[5], d[5];
        for (int i = 0; i < 5; ++i)
            c[i] = s[i] ^ s[i+5] ^ s[i+10] ^ s[i+15] ^ s[i+20];
        for (int i = 0; i < 5; ++i)
            d[i] = c[(i+4)%5] ^ rotl64(c[(i+1)%5], 1);
        for (int i = 0; i < 25; ++i)
            s[i] ^= d[i%5];

        // Rho + Pi
        uint64_t t = s[1], tmp;
        for (int i = 0; i < 24; ++i) {
            int j = PI[i];
            tmp  = s[j];
            s[j] = rotl64(t, RHO[i]);
            t    = tmp;
        }

        // Chi
        for (int i = 0; i < 25; i += 5) {
            uint64_t b[5];
            for (int j = 0; j < 5; ++j) b[j] = s[i+j];
            for (int j = 0; j < 5; ++j) s[i+j] = b[j] ^ (~b[(j+1)%5] & b[(j+2)%5]);
        }

        // Iota
        s[0] ^= RC[r];
    }
}

} // namespace detail

// Compute keccak-256 of raw bytes. Returns 32-byte digest.
inline std::array<uint8_t, 32> hash(const uint8_t* data, size_t len) {
    // rate = 1088 bits = 136 bytes for keccak-256
    static constexpr size_t RATE = 136;

    uint64_t s[25] = {};

    // Absorb full blocks
    size_t offset = 0;
    while (offset + RATE <= len) {
        for (size_t i = 0; i < RATE / 8; ++i) {
            uint64_t word = 0;
            std::memcpy(&word, data + offset + i * 8, 8);
            s[i] ^= word;
        }
        detail::keccak_f(s);
        offset += RATE;
    }

    // Pad final block
    uint8_t last[RATE] = {};
    std::memcpy(last, data + offset, len - offset);
    last[len - offset]  = 0x01;   // keccak padding (not SHA3's 0x06)
    last[RATE - 1]     |= 0x80;

    for (size_t i = 0; i < RATE / 8; ++i) {
        uint64_t word = 0;
        std::memcpy(&word, last + i * 8, 8);
        s[i] ^= word;
    }
    detail::keccak_f(s);

    // Squeeze 32 bytes
    std::array<uint8_t, 32> out;
    std::memcpy(out.data(), s, 32);
    return out;
}

inline std::array<uint8_t, 32> hash(const std::vector<uint8_t>& data) {
    return hash(data.data(), data.size());
}

inline std::array<uint8_t, 32> hash(const std::string& data) {
    return hash(reinterpret_cast<const uint8_t*>(data.data()), data.size());
}

// Return as lowercase hex string (no 0x prefix)
inline std::string hash_hex(const uint8_t* data, size_t len) {
    auto h = hash(data, len);
    static const char* HEX = "0123456789abcdef";
    std::string r;
    r.reserve(64);
    for (auto b : h) { r += HEX[b >> 4]; r += HEX[b & 0xf]; }
    return r;
}

} // namespace keccak
