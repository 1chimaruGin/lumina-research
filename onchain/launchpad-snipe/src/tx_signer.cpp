#include "tx_signer.hpp"
#include "keccak256.hpp"
#include "rlp.hpp"

// Suppress OpenSSL 3.0 deprecation warnings for EC_KEY API
// (we use legacy EC_KEY since EVP path for secp256k1 is more complex)
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wdeprecated-declarations"
#include <openssl/ec.h>
#include <openssl/bn.h>
#include <openssl/obj_mac.h>
#include <openssl/ecdsa.h>
#pragma GCC diagnostic pop

#include <stdexcept>
#include <cstring>

// BSC mainnet chain ID
static constexpr uint64_t CHAIN_ID = 56;

namespace snipe {

// ── helpers ──────────────────────────────────────────────────────────────────

static std::vector<uint8_t> hex_to_bytes(const std::string& hex) {
    const char* h = hex.c_str();
    size_t      n = hex.size();
    if (n >= 2 && h[0] == '0' && (h[1] == 'x' || h[1] == 'X')) { h += 2; n -= 2; }
    std::vector<uint8_t> out;
    out.reserve(n / 2);
    auto nibble = [](char c) -> uint8_t {
        if (c >= '0' && c <= '9') return c - '0';
        if (c >= 'a' && c <= 'f') return 10 + c - 'a';
        if (c >= 'A' && c <= 'F') return 10 + c - 'A';
        return 0;
    };
    for (size_t i = 0; i + 1 < n; i += 2)
        out.push_back((nibble(h[i]) << 4) | nibble(h[i+1]));
    return out;
}

static std::string bytes_to_hex(const uint8_t* b, size_t len) {
    static const char* HEX = "0123456789abcdef";
    std::string r = "0x";
    r.reserve(2 + len * 2);
    for (size_t i = 0; i < len; ++i) { r += HEX[b[i] >> 4]; r += HEX[b[i] & 0xf]; }
    return r;
}

static std::string pubkey_to_address(const std::vector<uint8_t>& pub) {
    // Ethereum address = keccak256(pub[1..64])[12..31] (last 20 bytes)
    auto h = keccak::hash(pub.data() + 1, 64);
    return bytes_to_hex(h.data() + 12, 20);
}

// ── TxSigner ─────────────────────────────────────────────────────────────────

TxSigner::TxSigner(const std::string& private_key_hex) {
    auto key_bytes = hex_to_bytes(private_key_hex);
    if (key_bytes.size() != 32)
        throw std::runtime_error("TxSigner: private key must be 32 bytes, got "
                                 + std::to_string(key_bytes.size()));
    privkey_ = key_bytes;

    // Derive public key via OpenSSL EC
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wdeprecated-declarations"
    EC_KEY* ec = EC_KEY_new_by_curve_name(NID_secp256k1);
    if (!ec) throw std::runtime_error("TxSigner: EC_KEY_new failed");

    BIGNUM* priv_bn = BN_bin2bn(privkey_.data(), 32, nullptr);
    if (!EC_KEY_set_private_key(ec, priv_bn)) {
        BN_free(priv_bn); EC_KEY_free(ec);
        throw std::runtime_error("TxSigner: EC_KEY_set_private_key failed");
    }

    const EC_GROUP* grp = EC_KEY_get0_group(ec);
    EC_POINT* pub_pt = EC_POINT_new(grp);
    BN_CTX* ctx = BN_CTX_new();
    EC_POINT_mul(grp, pub_pt, priv_bn, nullptr, nullptr, ctx);
    EC_KEY_set_public_key(ec, pub_pt);

    pubkey_.resize(65);
    EC_POINT_point2oct(grp, pub_pt, POINT_CONVERSION_UNCOMPRESSED,
                       pubkey_.data(), 65, ctx);

    BN_CTX_free(ctx);
    EC_POINT_free(pub_pt);
    BN_free(priv_bn);
    EC_KEY_free(ec);
#pragma GCC diagnostic pop

    address_ = pubkey_to_address(pubkey_);
}

TxSigner::~TxSigner() = default;

std::string TxSigner::address() const { return address_; }

std::string TxSigner::sign_tx(
        uint64_t nonce, uint64_t gas_price_wei, uint64_t gas_limit,
        const std::string& to, uint64_t value_wei,
        const std::string& data) const {

    auto to_bytes   = hex_to_bytes(to);
    if (to_bytes.size() != 20)
        throw std::runtime_error("sign_tx: 'to' must be 20 bytes");

    auto data_bytes = hex_to_bytes(data);

    // EIP-155 pre-sign RLP: [nonce, gasPrice, gasLimit, to, value, data, chainId, 0, 0]
    std::vector<rlp::Bytes> items = {
        rlp::encode_uint(nonce),
        rlp::encode_uint(gas_price_wei),
        rlp::encode_uint(gas_limit),
        rlp::encode_addr(to_bytes),
        rlp::encode_uint(value_wei),
        rlp::encode_bytes(data_bytes),
        rlp::encode_uint(CHAIN_ID),
        rlp::encode_uint(0),
        rlp::encode_uint(0),
    };
    rlp::Bytes presign = rlp::encode_list(items);
    auto hash = keccak::hash(presign.data(), presign.size());

#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wdeprecated-declarations"
    // Sign
    EC_KEY* ec = EC_KEY_new_by_curve_name(NID_secp256k1);
    BIGNUM* priv_bn = BN_bin2bn(privkey_.data(), 32, nullptr);
    EC_KEY_set_private_key(ec, priv_bn);
    const EC_GROUP* grp = EC_KEY_get0_group(ec);
    BN_CTX* ctx = BN_CTX_new();
    EC_POINT* pub_pt = EC_POINT_new(grp);
    EC_POINT_mul(grp, pub_pt, priv_bn, nullptr, nullptr, ctx);
    EC_KEY_set_public_key(ec, pub_pt);
    EC_POINT_free(pub_pt);

    ECDSA_SIG* sig = ECDSA_do_sign(hash.data(), 32, ec);
    // NOTE: do NOT free ec yet — grp points into it and we still need it below
    BN_free(priv_bn);

    if (!sig) { EC_KEY_free(ec); BN_CTX_free(ctx); throw std::runtime_error("sign_tx: ECDSA_do_sign failed"); }

    const BIGNUM* sig_r_bn;
    const BIGNUM* sig_s_bn;
    ECDSA_SIG_get0(sig, &sig_r_bn, &sig_s_bn);

    rlp::Bytes r_bytes(32, 0), s_bytes(32, 0);
    BN_bn2binpad(sig_r_bn, r_bytes.data(), 32);
    BN_bn2binpad(sig_s_bn, s_bytes.data(), 32);

    // Determine recovery ID:
    // For each candidate v (0=even y, 1=odd y), reconstruct R from r, compute
    // candidate pubkey Q = u1*G + u2*R where u1 = -e*r^-1, u2 = s*r^-1
    // Compare Q with our known public key.
    int recovery_id = -1;
    {
        const BIGNUM* order = EC_GROUP_get0_order(grp);  // grp still valid: ec not freed yet
        BIGNUM* r_bn    = BN_bin2bn(r_bytes.data(), 32, nullptr);
        BIGNUM* s_bn    = BN_bin2bn(s_bytes.data(), 32, nullptr);
        BIGNUM* e_bn    = BN_bin2bn(hash.data(),    32, nullptr);
        BIGNUM* r_inv   = BN_mod_inverse(nullptr, r_bn, order, ctx);

        // u1 = -e * r_inv mod n
        BIGNUM* u1 = BN_new();
        BN_mod_mul(u1, e_bn, r_inv, order, ctx);
        BN_sub(u1, order, u1);  // negate mod n

        // u2 = s * r_inv mod n
        BIGNUM* u2 = BN_new();
        BN_mod_mul(u2, s_bn, r_inv, order, ctx);

        for (int v = 0; v <= 1 && recovery_id < 0; ++v) {
            // Lift r to curve point with y-parity = v (0=even, 1=odd)
            EC_POINT* R = EC_POINT_new(grp);
            if (!EC_POINT_set_compressed_coordinates(grp, R, r_bn, v, ctx)) {
                EC_POINT_free(R);
                continue;
            }

            // Q = u1*G + u2*R
            EC_POINT* Q = EC_POINT_new(grp);
            EC_POINT_mul(grp, Q, u1, R, u2, ctx);

            // Export Q as uncompressed 65-byte public key
            uint8_t q_bytes[65];
            size_t q_len = EC_POINT_point2oct(grp, Q, POINT_CONVERSION_UNCOMPRESSED,
                                              q_bytes, 65, ctx);

            if (q_len == 65 && std::memcmp(q_bytes, pubkey_.data(), 65) == 0)
                recovery_id = v;

            EC_POINT_free(R);
            EC_POINT_free(Q);
        }

        BN_free(r_bn); BN_free(s_bn); BN_free(e_bn);
        BN_free(r_inv); BN_free(u1); BN_free(u2);
    }

    ECDSA_SIG_free(sig);
    EC_KEY_free(ec);   // now safe to free — grp no longer needed
    BN_CTX_free(ctx);
#pragma GCC diagnostic pop

    if (recovery_id < 0)
        throw std::runtime_error("sign_tx: could not determine recovery id");

    // EIP-155: v = chain_id * 2 + 35 + recovery_id
    uint64_t v = CHAIN_ID * 2 + 35 + static_cast<uint64_t>(recovery_id);

    // Final signed RLP: [nonce, gasPrice, gasLimit, to, value, data, v, r, s]
    std::vector<rlp::Bytes> signed_items = {
        rlp::encode_uint(nonce),
        rlp::encode_uint(gas_price_wei),
        rlp::encode_uint(gas_limit),
        rlp::encode_addr(to_bytes),
        rlp::encode_uint(value_wei),
        rlp::encode_bytes(data_bytes),
        rlp::encode_uint(v),
        rlp::encode_bytes(r_bytes),
        rlp::encode_bytes(s_bytes),
    };
    rlp::Bytes raw = rlp::encode_list(signed_items);
    return bytes_to_hex(raw.data(), raw.size());
}

} // namespace snipe
