#pragma once

#include <array>
#include <cstdint>
#include <cstring>
#include <string>
#include <string_view>
#include <chrono>

namespace snipe {

using Bytes20 = std::array<uint8_t, 20>;
using Bytes32 = std::array<uint8_t, 32>;
using Bytes4  = std::array<uint8_t, 4>;

struct Address {
    Bytes20 data{};
    bool operator==(const Address& o) const noexcept {
        return std::memcmp(data.data(), o.data.data(), 20) == 0;
    }
    bool operator!=(const Address& o) const noexcept { return !(*this == o); }
};

struct Uint256 {
    Bytes32 data{};
    uint64_t to_u64() const noexcept {
        uint64_t v = 0;
        for (int i = 24; i < 32; ++i) v = (v << 8) | data[i];
        return v;
    }
    __uint128_t to_u128() const noexcept {
        __uint128_t v = 0;
        for (int i = 16; i < 32; ++i) v = (v << 8) | data[i];
        return v;
    }
    bool is_zero() const noexcept {
        for (auto b : data) if (b) return false;
        return true;
    }
};

// How a KOL tx was detected
enum class DetectionType {
    PENDING,    // seen in mempool before confirmation — fast enough for front-run/fast-copy
    CONFIRMED   // seen in a mined block — only COPY mode possible (tx already on-chain)
};

inline const char* detection_type_str(DetectionType t) {
    return t == DetectionType::PENDING ? "PENDING" : "CONFIRMED";
}

// KOL transaction — populated from either mempool or confirmed block
struct PendingTx {
    std::string   hash;
    std::string   from;           // sender address (lowercase hex)
    std::string   to;             // contract address (lowercase hex)
    std::string   input;          // calldata (hex)
    std::string   value;          // BNB value in wei (hex)
    std::string   gas_price;      // gas price in wei (hex)
    std::string   gas;            // gas limit (hex)
    std::string   direction;      // "BUY", "SELL", or "UNKNOWN"
    uint64_t      nonce           = 0;
    uint64_t      block_number    = 0;   // 0 if PENDING
    DetectionType detection_type  = DetectionType::PENDING;
    std::chrono::steady_clock::time_point received_at;
};

// Front-running signal: target is buying a watched token
struct FrontRunSignal {
    std::string token;           // token being bought
    std::string target_wallet;   // who is buying (from PendingTx.from)
    std::string target_tx_hash;  // their pending tx hash
    uint64_t    target_gas_wei = 0;  // their gas price in wei
    uint64_t    target_value_wei = 0; // BNB they're spending in wei
    std::chrono::steady_clock::time_point received_at;
};

struct Timer {
    std::chrono::steady_clock::time_point start;
    Timer() : start(std::chrono::steady_clock::now()) {}
    double elapsed_us() const {
        return std::chrono::duration<double, std::micro>(
            std::chrono::steady_clock::now() - start).count();
    }
    double elapsed_ms() const { return elapsed_us() / 1000.0; }
};

}  // namespace snipe
