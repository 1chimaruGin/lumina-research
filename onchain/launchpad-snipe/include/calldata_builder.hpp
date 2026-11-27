#pragma once
#include <string>
#include <vector>
#include <cstdint>

namespace snipe {

class CalldataBuilder {
public:
    // hex_template: full calldata hex (selector + words) from a real buy tx.
    // token_word_index: 0-based index of the 32-byte word holding the token address.
    CalldataBuilder(const std::string& hex_template, int token_word_index);

    // Add sell template (optional). Call before build_sell().
    // sell_token_word:  word index for the token address in sell calldata.
    // sell_amount_word: word index for the uint256 token amount in sell calldata.
    void set_sell_template(const std::string& hex_template,
                           int sell_token_word, int sell_amount_word);

    // Return buy calldata with token_addr substituted at token_word_index.
    std::string build_buy(const std::string& token_addr) const;

    // Return sell calldata with token_addr and amount substituted.
    // amount_wei: raw token-wei value (already scaled by 1e18 if token has 18 decimals).
    //             Caller stores remaining_tokens in wei (from TokenPurchase event).
    std::string build_sell(const std::string& token_addr, double amount_wei) const;

    // Convert a raw token-wei double (already in wei) to a 64-char uint256 hex word.
    // Use this when the amount is already in wei (e.g. from TokenPurchase event).
    static std::string make_amount_word(double amount_wei);

    bool is_ready()   const { return ready_; }
    bool sell_ready() const { return sell_ready_; }

private:
    static std::vector<std::string> parse_template(const std::string& hex_template,
                                                    std::string& selector_out);

    std::string              selector_;
    std::vector<std::string> words_;
    int                      token_idx_  = -1;
    bool                     ready_      = false;

    std::string              sell_selector_;
    std::vector<std::string> sell_words_;
    int                      sell_token_idx_  = -1;
    int                      sell_amount_idx_ = -1;
    bool                     sell_ready_      = false;
};

} // namespace snipe
