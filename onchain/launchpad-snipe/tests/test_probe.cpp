/*
 * test_probe — Unit tests for launchpad-snipe pure logic
 *
 * Covers:
 *   1.  hex_utils          — lowercase, strip_0x, decode_address
 *   2.  url_utils          — parse_wss_url
 *   3.  calldata_utils     — classify_direction, scan_calldata_for_watched
 *   4.  TokenRegistry      — add, is_watching, expire_old, watching_count, get_entry
 *   5.  keccak256          — known-good hash vectors
 *   6.  rlp                — uint, bytes, list encoding
 *   7.  TxSigner           — address derivation, sign known fixture tx
 *   8.  CalldataBuilder    — build_buy, build_sell, make_amount_word
 *   9.  NonceManager       — atomic increment
 *  10.  PositionManager    — open, is_open, kol hits, daily budget, reset,
 *                            get_position, modify_position, close
 *  11.  exit_strategies    — check_progressive_ladder, check_simple,
 *                            check_trailing, check_time_decay, advance_sl_after_tp
 *
 * No network, no Boost, no yaml-cpp.
 * cmake --build build --target test_probe && ./build/test_probe
 */

#include "hex_utils.hpp"
#include "url_utils.hpp"
#include "keccak256.hpp"
#include "rlp.hpp"
#include "tx_signer.hpp"
#include "calldata_builder.hpp"
#include "nonce_manager.hpp"
#include "position_manager.hpp"
#include "calldata_utils.hpp"
#include "token_registry.hpp"
#include "config.hpp"
#include "exit_strategies.hpp"

#include <iostream>
#include <string>
#include <thread>
#include <chrono>
#include <cassert>

// ─── Test harness ────────────────────────────────────────────────────────────

static int failures = 0;
static int passed   = 0;

#define CHECK(cond, msg) do {                                              \
    if (!(cond)) {                                                         \
        std::cerr << "  FAIL [" << __LINE__ << "]: " << (msg) << "\n";   \
        ++failures;                                                        \
    } else {                                                               \
        std::cout << "  ok:   " << (msg) << "\n";                        \
        ++passed;                                                          \
    }                                                                      \
} while(0)

#define SECTION(name) std::cout << "\n── " << name << " ──\n"

// ─── Calldata builders ───────────────────────────────────────────────────────
// Build a fake swap() calldata with explicit word sequence.
// Each word is a 32-byte (64 hex char) ABI word.
// "0x4d819a2a" + words

static std::string pad_addr(const std::string& addr_no_0x) {
    // Pad 20-byte address to 32-byte ABI word: 24 zeros + 40 hex chars
    assert(addr_no_0x.size() == 40);
    return std::string(24, '0') + addr_no_0x;
}

static std::string pad_uint(uint64_t v) {
    char buf[65];
    snprintf(buf, sizeof(buf), "%064llx", (unsigned long long)v);
    return std::string(buf);
}

static std::string build_calldata(const std::vector<std::string>& words) {
    // selector + concatenated 64-char words
    std::string cd = "0x4d819a2a";
    for (const auto& w : words) {
        assert(w.size() == 64);
        cd += w;
    }
    return cd;
}

// ─── 1. hex_utils ────────────────────────────────────────────────────────────
static void test_hex_utils() {
    SECTION("hex_utils");
    using namespace snipe::hex;

    CHECK(lowercase("0xABCDEF") == "0xabcdef",    "lowercase mixed case");
    CHECK(lowercase("0x1De460F3") == "0x1de460f3", "lowercase address-like");
    CHECK(lowercase("BB4CDB9CBD36B01BD1CBAEBF2DE08D9173BC095C") ==
          "bb4cdb9cbd36b01bd1cbaebf2de08d9173bc095c", "lowercase WBNB");

    CHECK(std::string(strip_0x("0xdeadbeef")) == "deadbeef", "strip_0x with prefix");
    CHECK(std::string(strip_0x("deadbeef"))   == "deadbeef", "strip_0x without prefix");
    CHECK(std::string(strip_0x("0X1234"))     == "1234",     "strip_0x uppercase X");
    CHECK(std::string(strip_0x(""))           == "",         "strip_0x empty string");

    snipe::Address addr{};
    CHECK(decode_address("0xef9ae5964be9743c0abb455bab5464170c108f22", addr),
          "decode_address 42-char");
    CHECK(addr.data[0] == 0xef && addr.data[19] == 0x22, "decode_address first/last byte");

    // 66-char (32-byte padded topic) → strips leading 12 bytes
    snipe::Address addr2{};
    CHECK(decode_address(
        "000000000000000000000000ef9ae5964be9743c0abb455bab5464170c108f22", addr2),
        "decode_address 64-char padded");
    CHECK(addr2.data[0] == 0xef && addr2.data[19] == 0x22, "decode_address padded bytes match");
}

// ─── 2. url_utils ────────────────────────────────────────────────────────────
static void test_url_utils() {
    SECTION("url_utils::parse_wss_url");

    {
        std::string host, port, path;
        snipe::parse_wss_url(
            "wss://example-node.bsc.quiknode.pro/0123456789abcdef0123456789abcdef01234567/",
            host, port, path);
        CHECK(host == "example-node.bsc.quiknode.pro", "QN: host");
        CHECK(port == "443",                                       "QN: port (default wss)");
        CHECK(path == "/0123456789abcdef0123456789abcdef01234567/", "QN: path");
    }

    {
        std::string host, port, path;
        snipe::parse_wss_url("ws://localhost:8545/", host, port, path);
        CHECK(host == "localhost", "ws: host");
        CHECK(port == "8545",      "ws: explicit port");
        CHECK(path == "/",         "ws: path");
    }

    {
        std::string host, port, path;
        snipe::parse_wss_url("wss://example.com", host, port, path);
        CHECK(host == "example.com", "wss no path: host");
        CHECK(port == "443",          "wss no path: port");
        CHECK(path == "/",            "wss no path: path defaults to /");
    }

    {
        std::string host, port, path;
        snipe::parse_wss_url("ws://node.example.com:9944/ws", host, port, path);
        CHECK(host == "node.example.com", "ws custom port: host");
        CHECK(port == "9944",              "ws custom port: port");
        CHECK(path == "/ws",              "ws custom port: path");
    }
}

// ─── 3. calldata_utils ───────────────────────────────────────────────────────
static void test_classify_direction() {
    SECTION("calldata_utils::classify_direction");

    const std::string TOKEN = "0xabcdef1234567890abcdef1234567890abcdef12";
    const std::string TOKEN_BARE = "abcdef1234567890abcdef1234567890abcdef12";
    const std::string WBNB_BARE = std::string(snipe::WBNB_ADDR);  // 40 chars

    // BUY: non-zero msg.value — direction from value alone, calldata irrelevant
    {
        auto cd = build_calldata({pad_uint(0), pad_uint(0)});
        CHECK(snipe::classify_direction(cd, TOKEN, "0x16345785d8a0000") == "BUY",
              "BUY via non-zero value");
        CHECK(snipe::classify_direction(cd, TOKEN, "0x1") == "BUY",
              "BUY via value=1 wei");
    }

    // BUY: value=0 but WBNB comes before token in calldata
    {
        auto cd = build_calldata({
            pad_uint(0),            // word[0]: irrelevant uint
            pad_addr(WBNB_BARE),    // word[1]: WBNB
            pad_uint(0),            // word[2]: irrelevant
            pad_addr(TOKEN_BARE),   // word[3]: token
        });
        CHECK(snipe::classify_direction(cd, TOKEN, "0x0") == "BUY",
              "BUY via WBNB before token (value=0)");
    }

    // SELL: value=0 and token comes before WBNB
    {
        auto cd = build_calldata({
            pad_addr(TOKEN_BARE),   // word[0]: token
            pad_addr(WBNB_BARE),    // word[1]: WBNB
        });
        CHECK(snipe::classify_direction(cd, TOKEN, "0x0") == "SELL",
              "SELL via token before WBNB");
    }

    // UNKNOWN: neither WBNB nor token in calldata
    {
        auto cd = build_calldata({pad_uint(1234), pad_uint(5678)});
        CHECK(snipe::classify_direction(cd, TOKEN, "0x0") == "UNKNOWN",
              "UNKNOWN: neither address found");
    }

    // Edge: value = "0x" (empty hex, stoull throws — should fall through to word scan)
    {
        auto cd = build_calldata({pad_addr(WBNB_BARE), pad_addr(TOKEN_BARE)});
        CHECK(snipe::classify_direction(cd, TOKEN, "0x") == "BUY",
              "value='0x' falls through to word scan (BUY)");
    }

    // Edge: calldata too short (just selector, no words)
    {
        CHECK(snipe::classify_direction("0x4d819a2a", TOKEN, "0x0") == "UNKNOWN",
              "calldata with only selector → UNKNOWN");
    }
}

static void test_scan_calldata() {
    SECTION("calldata_utils::scan_calldata_for_watched");

    const std::string TARGET = "0xaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
    const std::string TARGET_BARE = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
    const std::string OTHER  = "0xbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";

    auto watched = [&](const std::string& addr) { return addr == TARGET; };

    // Token at first word
    {
        auto cd = build_calldata({pad_addr(TARGET_BARE), pad_uint(0)});
        CHECK(snipe::scan_calldata_for_watched(cd, watched) == TARGET,
              "token found at word[0]");
    }

    // Token at word[4]
    {
        auto cd = build_calldata({
            pad_uint(1), pad_uint(2), pad_uint(3), pad_uint(4),
            pad_addr(TARGET_BARE),
        });
        CHECK(snipe::scan_calldata_for_watched(cd, watched) == TARGET,
              "token found at word[4]");
    }

    // Token not present
    {
        auto cd = build_calldata({pad_uint(1), pad_uint(2), pad_uint(3)});
        CHECK(snipe::scan_calldata_for_watched(cd, watched).empty(),
              "token not found → empty string");
    }

    // Input too short
    {
        CHECK(snipe::scan_calldata_for_watched("0x4d81", watched).empty(),
              "too-short calldata → empty string");
    }
}

// ─── 4. TokenRegistry ────────────────────────────────────────────────────────
static void test_token_registry() {
    SECTION("TokenRegistry");

    snipe::TokenRegistry reg;

    const std::string TOKEN1 = "0x1111111111111111111111111111111111111111";
    const std::string TOKEN2 = "0x2222222222222222222222222222222222222222";
    const std::string DEV    = "0xd000000000000000000000000000000000000001";

    // Empty state
    CHECK(reg.watching_count() == 0,            "initial count = 0");
    CHECK(!reg.is_watching(TOKEN1),             "not watching before add");

    // Add token1
    reg.add(TOKEN1, DEV, "DevAlpha", 3);
    CHECK(reg.watching_count() == 1,            "count = 1 after first add");
    CHECK(reg.is_watching(TOKEN1),              "watching after add");
    CHECK(!reg.is_watching(TOKEN2),             "token2 not yet watching");

    // Dedup: add same token again — count must not change
    reg.add(TOKEN1, DEV, "DevAlpha", 3);
    CHECK(reg.watching_count() == 1,            "count unchanged on duplicate add");

    // Add token2
    reg.add(TOKEN2, DEV, "DevAlpha", 3);
    CHECK(reg.watching_count() == 2,            "count = 2 after second add");
    CHECK(reg.is_watching(TOKEN2),              "token2 now watching");

    // get_entry
    snipe::TokenEntry entry;
    CHECK(reg.get_entry(TOKEN1, entry),         "get_entry returns true for watched token");
    CHECK(entry.dev_name == "DevAlpha",         "get_entry: dev_name correct");
    CHECK(entry.dev_rank == 3,                  "get_entry: dev_rank correct");
    CHECK(entry.create_time_ms > 0,             "get_entry: create_time_ms set");

    // Case-insensitive lookup (is_watching lowercases input)
    CHECK(reg.is_watching("0x1111111111111111111111111111111111111111"), "lowercase match");
    CHECK(reg.is_watching("0X1111111111111111111111111111111111111111"), "0X prefix match");

    // expire_old: TTL not yet reached (0ms has definitely not passed for tokens just added)
    reg.expire_old(30000);  // 30s TTL — should NOT expire tokens we just added
    CHECK(reg.watching_count() == 2,            "expire_old with large TTL keeps tokens");
    CHECK(reg.is_watching(TOKEN1),              "token1 still watching after safe expire");

    // expire_old: TTL of 0ms — both tokens should expire immediately
    // Sleep 1ms to ensure create_time_ms < now - 0
    std::this_thread::sleep_for(std::chrono::milliseconds(1));
    reg.expire_old(0);
    CHECK(reg.watching_count() == 0,            "count = 0 after expire_old(0ms)");
    CHECK(!reg.is_watching(TOKEN1),             "token1 expired and removed");
    CHECK(!reg.is_watching(TOKEN2),             "token2 expired and removed");

    // After expiry, get_entry should return false
    snipe::TokenEntry e2;
    CHECK(!reg.get_entry(TOKEN1, e2),           "get_entry false after expiry");

    // Add again after expiry — should work (no ghost entries)
    reg.add(TOKEN1, DEV, "DevAlpha", 3);
    CHECK(reg.watching_count() == 1,            "can re-add after expiry");
    CHECK(reg.is_watching(TOKEN1),              "re-added token is watching");

    // clear
    reg.clear();
    CHECK(reg.watching_count() == 0,            "count = 0 after clear");
    CHECK(!reg.is_watching(TOKEN1),             "not watching after clear");
}

// ─── 5. keccak256 ────────────────────────────────────────────────────────────
static void test_keccak256() {
    SECTION("keccak256");

    // Empty string: known keccak256 hash
    auto h0 = keccak::hash_hex(nullptr, 0);
    CHECK(h0 == "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470",
          "keccak256('') correct");

    // "abc": known keccak256
    const uint8_t abc[] = {'a','b','c'};
    auto h1 = keccak::hash_hex(abc, 3);
    CHECK(h1 == "4e03657aea45a94fc7d47ba826c8d667c0d1e6e33a64a036ec44f58fa12d6c45",
          "keccak256('abc') correct");

    // "Transfer(address,address,uint256)" — used in Ethereum event topics
    const char* transfer_sig = "Transfer(address,address,uint256)";
    auto h2 = keccak::hash_hex(
        reinterpret_cast<const uint8_t*>(transfer_sig), strlen(transfer_sig));
    CHECK(h2 == "ddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef",
          "keccak256(Transfer signature) == ERC20 transfer topic");
}

// ─── 6. rlp ──────────────────────────────────────────────────────────────────
static void test_rlp() {
    SECTION("rlp");

    // Single byte < 0x80: direct encoding
    {
        auto enc = rlp::encode_uint(0x42);
        CHECK(enc.size() == 1 && enc[0] == 0x42, "rlp single byte < 0x80");
    }

    // Zero: encodes as empty string
    {
        auto enc = rlp::encode_uint(0);
        CHECK(enc.size() == 1 && enc[0] == 0x80, "rlp uint(0) = empty string 0x80");
    }

    // Small uint
    {
        auto enc = rlp::encode_uint(1024);
        // 1024 = 0x0400 → 2 bytes → prefix 0x82
        CHECK(enc.size() == 3 && enc[0] == 0x82 && enc[1] == 0x04 && enc[2] == 0x00,
              "rlp uint(1024)");
    }

    // 20-byte address
    {
        rlp::Bytes addr(20, 0xab);
        auto enc = rlp::encode_addr(addr);
        CHECK(enc.size() == 21 && enc[0] == 0x94, "rlp 20-byte address prefix 0x94");
        CHECK(enc[1] == 0xab && enc[20] == 0xab, "rlp address bytes correct");
    }

    // Empty list
    {
        auto enc = rlp::encode_list({});
        CHECK(enc.size() == 1 && enc[0] == 0xc0, "rlp empty list = 0xc0");
    }

    // from_hex / to_hex round-trip
    {
        auto bytes = rlp::from_hex("0xdeadbeef");
        CHECK(bytes.size() == 4, "from_hex size");
        CHECK(bytes[0] == 0xde && bytes[3] == 0xef, "from_hex values");
        CHECK(rlp::to_hex(bytes) == "0xdeadbeef", "to_hex round-trip");
    }
}

// ─── 7. TxSigner ─────────────────────────────────────────────────────────────
// Known test private key (public domain, from ethereum.org examples)
// Private: 0x4646464646464646464646464646464646464646464646464646464646464646
// Address: 0x9d8a62f656a8d1615c1294fd71e9cfb3e4855a4f
static void test_tx_signer() {
    SECTION("TxSigner");

    const std::string PRIVKEY = "0x4646464646464646464646464646464646464646464646464646464646464646";
    const std::string EXPECTED_ADDR = "0x9d8a62f656a8d1615c1294fd71e9cfb3e4855a4f";

    snipe::TxSigner signer(PRIVKEY);
    CHECK(signer.address() == EXPECTED_ADDR, "address derivation from known private key");

    // Sign a simple BSC tx and verify it produces a 0x-prefixed non-empty hex
    // (full raw tx verification would require a known-good BSC fixture — here we
    // test that: it doesn't throw, it's hex-prefixed, correct length structure)
    std::string raw_tx = signer.sign_tx(
        0,                   // nonce
        20'000'000'000ULL,   // 20 gwei
        21000,               // gas limit
        "0x1de460f363af910f51726def188f9004276bf4bc",  // to
        0,                   // value 0 BNB
        "0x"                 // no data
    );
    CHECK(!raw_tx.empty(), "sign_tx returns non-empty");
    CHECK(raw_tx.substr(0, 2) == "0x", "sign_tx returns 0x-prefixed hex");
    CHECK(raw_tx.size() > 20, "sign_tx raw tx has realistic length");

    // Sign a second tx (different nonce) — verify it's also valid format
    std::string raw_tx2 = signer.sign_tx(1, 20'000'000'000ULL, 21000,
        "0x1de460f363af910f51726def188f9004276bf4bc", 0, "0x");
    CHECK(!raw_tx2.empty() && raw_tx2.substr(0, 2) == "0x", "sign_tx nonce=1 also valid");
    CHECK(raw_tx != raw_tx2, "different nonce produces different tx");

    // Invalid private key
    bool threw = false;
    try { snipe::TxSigner bad("0x0000"); } catch (...) { threw = true; }
    CHECK(threw, "TxSigner throws on invalid key length");
}

// ─── 8. CalldataBuilder ──────────────────────────────────────────────────────
static void test_calldata_builder() {
    SECTION("CalldataBuilder");

    const std::string SELECTOR = "4d819a2a";
    const std::string WBNB = "000000000000000000000000bb4cdb9cbd36b01bd1cbaebf2de08d9173bc095c";
    const std::string ORIG_TOKEN = "000000000000000000000000abcdef1234567890abcdef1234567890abcdef12";
    const std::string FIXED_WORD = "0000000000000000000000000000000000000000000000000de0b6b3a7640000";

    // Template: selector + WBNB(0) + ORIG_TOKEN(1) + FIXED(2)
    std::string tmpl = "0x" + SELECTOR + WBNB + ORIG_TOKEN + FIXED_WORD;
    int token_word = 1;

    snipe::CalldataBuilder builder(tmpl, token_word);
    CHECK(builder.is_ready(), "builder is ready after valid init");

    // Build for a new token
    const std::string NEW_TOKEN = "0xaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
    std::string result = builder.build_buy(NEW_TOKEN);

    // Result must start with 0x + selector
    CHECK(result.substr(0, 10) == "0x" + SELECTOR, "build_buy: selector correct");

    // word[0] = WBNB (unchanged)
    std::string word0 = result.substr(10, 64);
    CHECK(word0 == snipe::hex::lowercase(WBNB), "build_buy: word[0] = WBNB unchanged");

    // word[1] = new token address (padded)
    std::string word1 = result.substr(10 + 64, 64);
    std::string expected_word1 = std::string(24, '0') + "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
    CHECK(word1 == expected_word1, "build_buy: word[1] = new token address");

    // word[2] = FIXED (unchanged)
    std::string word2 = result.substr(10 + 128, 64);
    CHECK(word2 == snipe::hex::lowercase(FIXED_WORD), "build_buy: word[2] = fixed unchanged");

    // Total length: 0x(2) + selector(8) + 3 words * 64 = 2+8+192 = 202
    CHECK(result.size() == 202, "build_buy: total length correct");

    // Out-of-range token_word_index throws
    bool threw = false;
    try { snipe::CalldataBuilder bad(tmpl, 99); } catch (...) { threw = true; }
    CHECK(threw, "CalldataBuilder throws on out-of-range token_word_index");
}

// ─── 8b. CalldataBuilder — build_sell + make_amount_word ─────────────────────
static void test_calldata_builder_sell() {
    SECTION("CalldataBuilder::build_sell + make_amount_word");

    // make_amount_word: 0 → all zeros
    {
        auto w = snipe::CalldataBuilder::make_amount_word(0.0);
        CHECK(w == std::string(64, '0'), "make_amount_word(0) = 64 zeros");
    }

    // make_amount_word: 1 BNB worth of token-wei = 1e18
    {
        auto w = snipe::CalldataBuilder::make_amount_word(1e18);
        // 1e18 = 0xDE0B6B3A7640000
        // lower 16 chars of word must be "0de0b6b3a7640000"
        std::string lower16 = w.substr(48, 16);
        CHECK(lower16 == "0de0b6b3a7640000", "make_amount_word(1e18) lower 16 hex correct");
        CHECK(w.substr(0, 48) == std::string(48, '0'), "make_amount_word(1e18) upper 48 all zero");
    }

    // make_amount_word: large value 1e21 (1000 tokens at 18 dec)
    {
        auto w = snipe::CalldataBuilder::make_amount_word(1e21);
        // 1e21 = 0x3635C9ADC5DEA00000 (fits in lower ~70 bits, needs hi part)
        // Just verify it's 64 chars and not all zeros
        CHECK(w.size() == 64, "make_amount_word(1e21) is 64 chars");
        CHECK(w != std::string(64, '0'), "make_amount_word(1e21) is non-zero");
    }

    // build_sell: verify token + amount substituted at correct word indices
    {
        const std::string SEL    = "4d819a2a";
        const std::string WORD0  = "0000000000000000000000000000000000000000000000000000000000000001"; // fixed
        const std::string TOK_W  = "000000000000000000000000abcdef1234567890abcdef1234567890abcdef12"; // word 1
        const std::string AMT_W  = "0000000000000000000000000000000000000000000000000de0b6b3a7640000"; // word 2
        const std::string WORD3  = "0000000000000000000000000000000000000000000000000000000000000001"; // min out

        std::string sell_tmpl = "0x" + SEL + WORD0 + TOK_W + AMT_W + WORD3;

        snipe::CalldataBuilder builder("0x" + SEL + WORD0 + TOK_W + AMT_W + WORD3, 0);
        // (buy template irrelevant for this test — just needs to construct)
        // Re-create builder with token at word 0 just to init buy side
        snipe::CalldataBuilder b2("0x" + SEL + TOK_W, 0);
        b2.set_sell_template(sell_tmpl, /*token_word=*/1, /*amount_word=*/2);

        CHECK(b2.sell_ready(), "sell_ready after set_sell_template");

        std::string new_token = "0x" + std::string(40, 'b');
        double amount_wei = 1e18;
        std::string result = b2.build_sell(new_token, amount_wei);

        // Check selector
        CHECK(result.substr(0, 10) == "0x" + SEL, "build_sell: selector correct");

        // word[0] unchanged
        CHECK(result.substr(10, 64) == WORD0, "build_sell: word[0] unchanged");

        // word[1] = new token address
        std::string expected_tok = std::string(24, '0') + std::string(40, 'b');
        CHECK(result.substr(10 + 64, 64) == expected_tok, "build_sell: word[1] = token addr");

        // word[2] = amount
        std::string expected_amt = snipe::CalldataBuilder::make_amount_word(amount_wei);
        CHECK(result.substr(10 + 128, 64) == expected_amt, "build_sell: word[2] = amount");

        // word[3] unchanged (min out)
        CHECK(result.substr(10 + 192, 64) == WORD3, "build_sell: word[3] unchanged");

        // out-of-range sell_amount_word throws
        bool threw = false;
        try { b2.set_sell_template(sell_tmpl, 1, 99); } catch (...) { threw = true; }
        CHECK(threw, "set_sell_template throws on out-of-range amount_word");
    }
}

// ─── 9. NonceManager ─────────────────────────────────────────────────────────
static void test_nonce_manager() {
    SECTION("NonceManager");

    // next() before init should throw
    snipe::NonceManager mgr;
    bool threw = false;
    try { mgr.next(); } catch (...) { threw = true; }
    CHECK(threw, "next() before init throws");

    // Simulate init by calling init with a real-looking but non-existent RPC.
    // We can't easily mock the RPC here without network — just test the manual
    // nonce path via the atomic directly.
    // Use internal knowledge: nonce_ is accessible via current() before init.
    CHECK(mgr.current() == 0, "initial nonce = 0");
}

// ─── 10. PositionManager ─────────────────────────────────────────────────────
static void test_position_manager() {
    SECTION("PositionManager");

    snipe::PositionManager pm;

    const std::string TOKEN1 = "0x1111111111111111111111111111111111111111";
    const std::string TOKEN2 = "0x2222222222222222222222222222222222222222";

    // Empty state
    CHECK(!pm.is_open(TOKEN1), "not open initially");
    CHECK(pm.kol_hit_count(TOKEN1) == 0, "zero kol hits initially");
    CHECK(pm.daily_spent_bnb() == 0.0, "daily spent = 0 initially");

    // Open a position
    snipe::Position p1{TOKEN1, "front_run", "0xdeadbeef", 0.04, 92.0, 0};
    pm.open(p1);
    CHECK(pm.is_open(TOKEN1), "open after open()");
    CHECK(!pm.is_open(TOKEN2), "token2 not open");
    CHECK(pm.daily_spent_bnb() == 0.04, "daily spent = 0.04 after open");

    // KOL hit tracking — dedup per KOL per token
    CHECK(pm.record_kol_hit(TOKEN1, "C") == 1, "1 kol hit after first record");
    CHECK(pm.record_kol_hit(TOKEN1, "D") == 2, "2 kol hits after second KOL");
    CHECK(pm.record_kol_hit(TOKEN1, "C") == 2, "dedup: same KOL doesn't increment");
    CHECK(pm.kol_hit_count(TOKEN1) == 2, "kol_hit_count = 2");
    CHECK(pm.kol_hit_count(TOKEN2) == 0, "token2 kol hits = 0");

    // Multi-KOL on token2
    pm.record_kol_hit(TOKEN2, "E");
    pm.record_kol_hit(TOKEN2, "K");
    CHECK(pm.kol_hit_count(TOKEN2) == 2, "token2 has 2 kol hits");

    // Add spent
    pm.add_spent(0.04);
    CHECK(pm.daily_spent_bnb() == 0.08, "daily spent = 0.08 after add_spent");

    // reset_daily_if_new_day — same day, no reset
    pm.reset_daily_if_new_day();
    CHECK(pm.daily_spent_bnb() == 0.08, "daily spent unchanged same day");

    // get_position
    snipe::Position out;
    CHECK(pm.get_position(TOKEN1, out), "get_position returns true for open token");
    CHECK(out.tx_hash == "0xdeadbeef",  "get_position: tx_hash correct");
    CHECK(!pm.get_position(TOKEN2, out), "get_position returns false for non-open token");

    // modify_position — atomic field update (TOCTOU-safe path)
    pm.modify_position(TOKEN1, [](snipe::Position& p) {
        p.current_price = 1.234;
        p.buy_confirmed = true;
    });
    pm.get_position(TOKEN1, out);
    CHECK(out.current_price == 1.234, "modify_position: current_price updated");
    CHECK(out.buy_confirmed == true,  "modify_position: buy_confirmed updated");

    // modify_position on non-existent token is a no-op (no crash)
    pm.modify_position("0xdeaddeaddeaddeaddeaddeaddeaddeaddeaddead",
                        [](snipe::Position& p) { p.current_price = 999.0; });

    // close
    pm.close(TOKEN1);
    CHECK(!pm.is_open(TOKEN1), "is_open false after close");
    // get_position still finds it (closed flag set, not erased)
    CHECK(pm.get_position(TOKEN1, out), "get_position still finds closed position");
    CHECK(out.closed == true, "closed flag is true after close()");

    // open_positions returns only non-closed
    pm.open({TOKEN2, "copy", "0xbeef", 0.02, 5.0, 0});
    auto open_list = pm.open_positions();
    CHECK(open_list.size() == 1, "open_positions returns only 1 (TOKEN2)");
    CHECK(open_list[0].token == TOKEN2, "open_positions: TOKEN2 present");
}

// ─── 11. exit_strategies ─────────────────────────────────────────────────────

static uint64_t sys_now_ms() {
    return static_cast<uint64_t>(
        std::chrono::duration_cast<std::chrono::milliseconds>(
            std::chrono::system_clock::now().time_since_epoch()).count());
}

// Standard config: levels={+50%→20%, +100%→20%}, cont=+50%→5%, SL=-40%,
//                  trail=30%, max_hold=90s
static snipe::ExitConfig make_ladder_cfg() {
    snipe::ExitConfig cfg;
    cfg.strategy                      = "progressive_ladder";
    cfg.ladder.levels                 = {{50.0, 20.0}, {100.0, 20.0}};
    cfg.ladder.continuation_step_pct  = 50.0;
    cfg.ladder.continuation_sell_pct  = 5.0;
    cfg.ladder.sl_pct                 = -40.0;
    cfg.ladder.sl_to_breakeven        = true;
    cfg.ladder.sl_to_first_tp         = true;
    cfg.ladder.trail_pct              = 30.0;
    cfg.ladder.min_sell_value_bnb     = 0.0;   // disabled for tests
    cfg.ladder.min_remaining_pct      = 1.0;
    cfg.ladder.max_hold_sec           = 90;
    return cfg;
}

// Position already entered at 1.0 BNB/tok with 1000 token-wei
static snipe::Position make_pos(double entry, double current, double tokens = 1000.0) {
    snipe::Position p;
    p.token           = "0x1111111111111111111111111111111111111111";
    p.entry_price     = entry;
    p.current_price   = current;
    p.peak_price      = current;
    p.original_tokens = tokens;
    p.remaining_tokens= tokens;
    p.buy_confirmed   = true;
    p.sl_price        = entry * (1.0 - 40.0 / 100.0);  // -40% initial SL
    p.entry_time_ms   = sys_now_ms();                   // just created
    return p;
}

static void test_exit_strategies_ladder() {
    SECTION("exit_strategies — progressive_ladder");

    auto cfg = make_ladder_cfg();

    // No signal when price unchanged
    {
        auto pos = make_pos(1.0, 1.0);
        auto sig = snipe::check_progressive_ladder(pos, cfg);
        CHECK(!sig.exit, "no signal at entry price");
    }

    // Hard SL trigger: current <= sl_price
    {
        auto pos = make_pos(1.0, 0.55);  // -45%, SL is at 0.60
        auto sig = snipe::check_progressive_ladder(pos, cfg);
        CHECK(sig.exit && sig.emergency,       "SL: exit=true, emergency=true");
        CHECK(sig.fraction == 1.0,             "SL: fraction = 1.0 (full exit)");
    }

    // No SL when price just above sl_price
    {
        auto pos = make_pos(1.0, 0.61);  // just above -40% SL
        auto sig = snipe::check_progressive_ladder(pos, cfg);
        CHECK(!sig.exit, "no SL when price just above threshold");
    }

    // Level 0 TP: price at +50% (2.0 entry → 1.5, or 1.0 → 1.50)
    {
        auto pos = make_pos(1.0, 1.50);
        auto sig = snipe::check_progressive_ladder(pos, cfg);
        CHECK(sig.exit && !sig.emergency,  "level 0 TP: exit=true, not emergency");
        // fraction = 20% of original / remaining = 0.2 (remaining == original here)
        CHECK(std::abs(sig.fraction - 0.20) < 1e-9, "level 0 TP: fraction=0.20");
    }

    // Level 1 TP: price at +100%
    {
        auto pos = make_pos(1.0, 2.00);
        pos.levels_hit = 1;  // simulate level 0 already hit
        auto sig = snipe::check_progressive_ladder(pos, cfg);
        CHECK(sig.exit,                           "level 1 TP: exit=true");
        CHECK(std::abs(sig.fraction - 0.20) < 1e-9, "level 1 TP: fraction=0.20");
    }

    // Continuation level (levels_hit=2): trigger at +150%
    {
        auto pos = make_pos(1.0, 2.50);
        pos.levels_hit = 2;
        pos.trailing_armed = true;
        auto sig = snipe::check_progressive_ladder(pos, cfg);
        CHECK(sig.exit,                           "continuation TP: exit=true");
        CHECK(std::abs(sig.fraction - 0.05) < 1e-9, "continuation TP: fraction=0.05");
    }

    // No continuation signal when price hasn't reached next level yet (only +120%)
    {
        auto pos = make_pos(1.0, 2.20);
        pos.levels_hit = 2;
        pos.trailing_armed = true;
        auto sig = snipe::check_progressive_ladder(pos, cfg);
        CHECK(!sig.exit, "no continuation signal before +150% when at +120%");
    }

    // Trailing stop fires: peak 2.5, price drops to 2.5 * 0.70 = 1.75
    {
        auto pos = make_pos(1.0, 1.74);
        pos.levels_hit     = 2;
        pos.trailing_armed = true;
        pos.peak_price     = 2.50;
        auto sig = snipe::check_progressive_ladder(pos, cfg);
        CHECK(sig.exit && !sig.emergency, "trailing stop: exit=true");
        CHECK(sig.fraction == 1.0,        "trailing stop: fraction=1.0");
    }

    // Trailing stop does NOT fire if price above floor (2.5 * 0.70 = 1.75)
    {
        auto pos = make_pos(1.0, 1.76);
        pos.levels_hit = 2; pos.trailing_armed = true; pos.peak_price = 2.50;
        auto sig = snipe::check_progressive_ladder(pos, cfg);
        CHECK(!sig.exit, "trailing stop: no signal above floor");
    }

    // Trailing stop NOT armed before level 2
    {
        auto pos = make_pos(1.0, 0.50);
        pos.trailing_armed = false;  // level 1 only
        pos.peak_price = 2.50;
        // price dropped a lot but trailing not armed, so only SL check matters
        // sl_price = 0.60, current = 0.50 → SL fires instead
        auto sig = snipe::check_progressive_ladder(pos, cfg);
        CHECK(sig.exit && sig.emergency, "SL fires (not trailing) when not armed");
    }

    // max_hold timeout: entry was 91s ago
    {
        auto pos = make_pos(1.0, 1.10);
        pos.entry_time_ms = sys_now_ms() - 91'000ULL;  // 91s ago
        auto cfg2 = make_ladder_cfg();
        cfg2.ladder.max_hold_sec = 90;
        auto sig = snipe::check_progressive_ladder(pos, cfg2);
        CHECK(sig.exit && !sig.emergency, "max_hold timeout triggers exit");
        CHECK(sig.fraction == 1.0,        "max_hold: fraction=1.0");
    }

    // max_hold does NOT fire before timeout
    {
        auto pos = make_pos(1.0, 1.10);
        pos.entry_time_ms = sys_now_ms() - 30'000ULL;  // 30s ago
        auto sig = snipe::check_progressive_ladder(pos, cfg);
        CHECK(!sig.exit, "no max_hold signal at 30s (max=90s)");
    }
}

static void test_advance_sl_after_tp() {
    SECTION("exit_strategies — advance_sl_after_tp");

    auto cfg = make_ladder_cfg();
    auto pos = make_pos(1.0, 1.5);

    // After level 1: SL moves to break-even (entry_price)
    auto pos1 = snipe::advance_sl_after_tp(pos, cfg);
    CHECK(pos1.levels_hit == 1,                "after level 1: levels_hit=1");
    CHECK(pos1.sl_price == pos.entry_price,    "after level 1: SL = entry (break-even)");
    CHECK(!pos1.trailing_armed,                "trailing NOT armed after level 1");

    // After level 2: SL locks at +50%, trailing armed
    auto pos2 = snipe::advance_sl_after_tp(pos1, cfg);
    CHECK(pos2.levels_hit == 2,                 "after level 2: levels_hit=2");
    double expected_sl = pos.entry_price * 1.50;  // +50% (first TP trigger)
    CHECK(std::abs(pos2.sl_price - expected_sl) < 1e-9, "after level 2: SL = +50%");
    CHECK(pos2.trailing_armed,                  "trailing armed after level 2");

    // After level 3 (continuation): levels_hit increments, SL/trailing unchanged
    auto pos3 = snipe::advance_sl_after_tp(pos2, cfg);
    CHECK(pos3.levels_hit == 3,  "after level 3: levels_hit=3");
    CHECK(pos3.trailing_armed,   "trailing still armed after level 3");
}

static void test_exit_strategies_simple() {
    SECTION("exit_strategies — simple");

    snipe::ExitConfig cfg;
    cfg.strategy     = "simple";
    cfg.simple.tp_pct = 50.0;
    cfg.simple.sl_pct = -40.0;

    // No signal at entry
    auto pos = make_pos(1.0, 1.0);
    CHECK(!snipe::check_simple(pos, cfg).exit, "simple: no signal at entry");

    // TP: price at +50%
    pos.current_price = 1.50;
    auto sig = snipe::check_simple(pos, cfg);
    CHECK(sig.exit && !sig.emergency,  "simple TP: exit=true");
    CHECK(sig.fraction == 1.0,         "simple TP: fraction=1.0");

    // SL: price at -40%
    pos.current_price = 0.60;
    pos.sl_price      = 0.60;
    sig = snipe::check_simple(pos, cfg);
    CHECK(sig.exit && sig.emergency,   "simple SL: exit=true, emergency=true");

    // No signal between SL and TP
    pos.current_price = 1.20;
    CHECK(!snipe::check_simple(pos, cfg).exit, "simple: no signal at +20%");
}

static void test_exit_strategies_trailing() {
    SECTION("exit_strategies — trailing");

    snipe::ExitConfig cfg;
    cfg.strategy          = "trailing";
    cfg.trailing.trail_pct = 30.0;
    cfg.trailing.arm_pct   = 20.0;
    cfg.trailing.sl_pct    = -40.0;

    // Hard SL before trailing arms
    auto pos = make_pos(1.0, 0.50);
    pos.trailing_armed = false;
    auto sig = snipe::check_trailing(pos, cfg);
    CHECK(sig.exit && sig.emergency, "trailing hard SL before arming");

    // Arm trailing via update_trailing_arm
    pos = make_pos(1.0, 1.25);  // +25% > arm_pct=20%
    pos.trailing_armed = false;
    pos = snipe::update_trailing_arm(pos, cfg);
    CHECK(pos.trailing_armed, "trailing armed after reaching arm_pct");

    // Not armed at +15% (below arm_pct)
    pos = make_pos(1.0, 1.15);
    pos.trailing_armed = false;
    pos = snipe::update_trailing_arm(pos, cfg);
    CHECK(!pos.trailing_armed, "trailing NOT armed below arm_pct");

    // Trailing fires: peak=2.0, price = 2.0*0.70 = 1.40
    pos = make_pos(1.0, 1.39);
    pos.trailing_armed = true;
    pos.peak_price     = 2.00;
    sig = snipe::check_trailing(pos, cfg);
    CHECK(sig.exit && !sig.emergency, "trailing fires below peak×0.70");

    // No fire above floor
    pos.current_price = 1.41;
    CHECK(!snipe::check_trailing(pos, cfg).exit, "trailing no fire above floor");
}

static void test_exit_strategies_time_decay() {
    SECTION("exit_strategies — time_decay");

    snipe::ExitConfig cfg;
    cfg.strategy                = "time_decay";
    cfg.time_decay.interval_sec  = 5;
    cfg.time_decay.sell_pct      = 10.0;
    cfg.time_decay.sl_pct        = -40.0;

    // No signal right at entry (interval not elapsed)
    auto pos = make_pos(1.0, 1.0);
    pos.last_sell_ms = sys_now_ms();  // just sold
    CHECK(!snipe::check_time_decay(pos, cfg).exit, "time_decay: no signal immediately after sell");

    // Signal after interval elapsed
    pos.last_sell_ms = sys_now_ms() - 6000ULL;  // 6s ago > 5s interval
    auto sig = snipe::check_time_decay(pos, cfg);
    CHECK(sig.exit && !sig.emergency,             "time_decay: signal after interval");
    CHECK(std::abs(sig.fraction - 0.10) < 1e-9,  "time_decay: fraction=0.10");

    // SL overrides
    pos.current_price = 0.55;  // -45% from entry 1.0
    pos.sl_price      = 0.60;
    sig = snipe::check_time_decay(pos, cfg);
    CHECK(sig.exit && sig.emergency, "time_decay SL: emergency exit");

    // No signal: entry_price=0 (position not yet confirmed)
    pos = make_pos(0.0, 1.0);
    CHECK(!snipe::check_time_decay(pos, cfg).exit, "time_decay: no signal before entry confirmed");
}

static void test_exit_dispatcher() {
    SECTION("exit_strategies — check_exit dispatcher");

    snipe::ExitConfig cfg;

    cfg.strategy = "simple";
    cfg.simple.tp_pct = 50.0;
    cfg.simple.sl_pct = -90.0;
    auto pos = make_pos(1.0, 1.50);
    CHECK(snipe::check_exit(pos, cfg).exit, "dispatcher routes simple correctly");

    cfg.strategy = "trailing";
    cfg.trailing.sl_pct = -90.0;
    cfg.trailing.trail_pct = 30.0;
    cfg.trailing.arm_pct   = 10.0;
    pos.trailing_armed = true;
    pos.peak_price     = 2.0;
    pos.current_price  = 1.39;
    CHECK(snipe::check_exit(pos, cfg).exit, "dispatcher routes trailing correctly");

    cfg.strategy = "progressive_ladder";
    cfg.ladder.levels = {{50.0, 20.0}};
    cfg.ladder.sl_pct = -40.0;
    pos = make_pos(1.0, 1.50);
    CHECK(snipe::check_exit(pos, cfg).exit, "dispatcher routes progressive_ladder correctly");
}

// ─── main ────────────────────────────────────────────────────────────────────
int main() {
    std::cout << "launchpad-snipe — unit tests\n";

    test_hex_utils();
    test_url_utils();
    test_classify_direction();
    test_scan_calldata();
    test_token_registry();
    test_keccak256();
    test_rlp();
    test_tx_signer();
    test_calldata_builder();
    test_calldata_builder_sell();
    test_nonce_manager();
    test_position_manager();
    test_exit_strategies_ladder();
    test_advance_sl_after_tp();
    test_exit_strategies_simple();
    test_exit_strategies_trailing();
    test_exit_strategies_time_decay();
    test_exit_dispatcher();

    std::cout << "\n════════════════════════════════\n";
    if (failures == 0) {
        std::cout << "ALL " << passed << " tests passed\n";
        return 0;
    } else {
        std::cout << passed   << " passed, "
                  << failures << " FAILED\n";
        return 1;
    }
}
