#include "sell_engine.hpp"
#include "hex_utils.hpp"
#include "decision.hpp"  // for TradeMode::COPY

#include <iostream>
#include <stdexcept>
#include <cstdio>

namespace snipe {

// ERC20 approve(address,uint256) selector
static constexpr const char* APPROVE_SELECTOR = "095ea7b3";

// Build approve calldata: approve(aggregator, uint256.max)
static std::string build_approve(const std::string& aggregator) {
    std::string ag = hex::lowercase(aggregator);
    if (ag.size() >= 2 && ag[0] == '0' && ag[1] == 'x') ag = ag.substr(2);
    if (ag.size() != 40) throw std::runtime_error("SellEngine: invalid aggregator address");
    // word[0]: spender (left-padded address)
    // word[1]: uint256.max (all f's)
    return std::string("0x") + APPROVE_SELECTOR
         + std::string(24, '0') + ag                     // word 0
         + std::string(64, 'f');                          // word 1 = uint256.max
}

SellEngine::SellEngine(const Config& cfg,
                        CalldataBuilder& builder,
                        TxSigner& signer,
                        NonceManager& nonces,
                        Submitter& submitter)
    : cfg_(cfg), builder_(builder), signer_(signer),
      nonces_(nonces), submitter_(submitter) {}

std::string SellEngine::send_approve(const std::string& token_addr) {
    std::string calldata = build_approve(cfg_.aggregator);
    uint64_t nonce     = nonces_.next();
    uint64_t gas_wei   = static_cast<uint64_t>(cfg_.exit.sell_gas_gwei * 1e9);

    auto raw_tx = signer_.sign_tx(nonce, gas_wei, 60000,
                                   token_addr,  // to = token contract
                                   0,           // value = 0
                                   calldata);

    auto result = submitter_.send(raw_tx, TradeMode::COPY);
    if (!result.success)
        throw std::runtime_error("approve failed: " + result.error);

    std::cout << "[SELL_ENGINE] approve sent  token=" << token_addr.substr(0, 12)
              << "...  hash=" << result.tx_hash.substr(0, 14) << "...\n";
    return result.tx_hash;
}

SubmitResult SellEngine::send_sell(const std::string& token_addr, double amount_wei) {
    if (!builder_.sell_ready())
        throw std::runtime_error("SellEngine: sell calldata template not configured");
    if (amount_wei <= 0.0)
        throw std::runtime_error("SellEngine: amount_wei must be > 0");

    std::string calldata = builder_.build_sell(token_addr, amount_wei);
    uint64_t nonce   = nonces_.next();
    uint64_t gas_wei = static_cast<uint64_t>(cfg_.exit.sell_gas_gwei * 1e9);

    auto raw_tx = signer_.sign_tx(nonce, gas_wei,
                                   cfg_.exit.sell_gas_limit,
                                   cfg_.aggregator,
                                   0,         // value = 0 (selling tokens, not BNB)
                                   calldata);

    auto result = submitter_.send(raw_tx, TradeMode::COPY);
    if (result.success) {
        std::cout << "[SELL_ENGINE] sell sent  token=" << token_addr.substr(0, 12)
                  << "...  amount_wei=" << static_cast<uint64_t>(amount_wei)
                  << "  hash=" << result.tx_hash.substr(0, 14) << "...\n";
    } else {
        std::cerr << "[SELL_ENGINE] sell FAILED  token=" << token_addr.substr(0, 12)
                  << "...  error=" << result.error << "\n";
    }
    return result;
}

} // namespace snipe
