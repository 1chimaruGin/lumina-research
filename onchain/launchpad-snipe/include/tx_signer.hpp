#pragma once
// EIP-155 legacy transaction signer for BSC (chain_id = 56).
// Uses OpenSSL EC with NID_secp256k1 — no extra library needed.

#include <cstdint>
#include <string>
#include <vector>

namespace snipe {

class TxSigner {
public:
    // private_key_hex: 32-byte private key as hex string (with or without 0x).
    // Throws std::runtime_error on invalid key.
    explicit TxSigner(const std::string& private_key_hex);
    ~TxSigner();

    TxSigner(const TxSigner&) = delete;
    TxSigner& operator=(const TxSigner&) = delete;

    // Build + sign a BSC legacy tx (EIP-155, chain_id=56).
    // Returns "0x"-prefixed RLP-encoded signed tx hex.
    std::string sign_tx(
        uint64_t nonce,
        uint64_t gas_price_wei,
        uint64_t gas_limit,
        const std::string& to,    // 0x-prefixed 20-byte address
        uint64_t value_wei,
        const std::string& data   // 0x-prefixed calldata hex
    ) const;

    // Return the wallet address derived from the private key.
    std::string address() const;

private:
    std::vector<uint8_t> privkey_;   // 32 bytes
    std::vector<uint8_t> pubkey_;    // 65 bytes uncompressed
    std::string          address_;   // 0x + 40 hex chars
};

} // namespace snipe
