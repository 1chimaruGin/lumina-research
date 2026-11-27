#include "price_tracker.hpp"
#include "url_utils.hpp"
#include "hex_utils.hpp"

#include <boost/beast/core.hpp>
#include <boost/beast/ssl.hpp>
#include <boost/beast/websocket.hpp>
#include <boost/beast/websocket/ssl.hpp>
#include <boost/asio/connect.hpp>
#include <boost/asio/ip/tcp.hpp>
#include <boost/asio/ssl/stream.hpp>
#include <nlohmann/json.hpp>

#include <sys/socket.h>
#include <iostream>
#include <thread>
#include <chrono>
#include <cmath>

namespace beast     = boost::beast;
namespace websocket = beast::websocket;
namespace net       = boost::asio;
namespace ssl       = net::ssl;
using tcp  = net::ip::tcp;
using json = nlohmann::json;

// TOKEN_PURCHASE / TOKEN_SALE topics (from bsc-analyzer/include/lumina/fourmeme/constants.h)
// TokenPurchase(address token, address buyer, uint256 requestId, uint256 tokensOut,
//               uint256 bnbIn, uint256 fee, uint256 tokenReserve, uint256 totalFunds)
static constexpr const char* TOPIC_TOKEN_PURCHASE =
    "0x7db52723a3b2cdd6164364b3b766e65e540d7be48ffa89582956d8eaebe62942";
static constexpr const char* TOPIC_TOKEN_SALE =
    "0x0a5575b3648bae2210cee56bf33254cc1ddfbc7bf637c0af2ac18b14fb1bae19";

namespace snipe {

// ── uint256 word → double (handles values up to 2^128 via two uint64_t halves) ─
static double word_to_double(const std::string& raw, size_t char_offset) {
    if (raw.size() < char_offset + 64) return 0.0;
    const std::string w = raw.substr(char_offset, 64);
    try {
        uint64_t hi = std::stoull(w.substr(32, 16), nullptr, 16);
        uint64_t lo = std::stoull(w.substr(48, 16), nullptr, 16);
        return static_cast<double>(hi) * 1.8446744073709552e19 + static_cast<double>(lo);
    } catch (...) { return 0.0; }
}

// ── Make WSS connection ───────────────────────────────────────────────────────
static websocket::stream<ssl::stream<tcp::socket>>
make_wss(net::io_context& ioc, ssl::context& ctx,
         const std::string& host, const std::string& port, const std::string& path) {
    tcp::resolver resolver{ioc};
    auto results = resolver.resolve(host, port);
    websocket::stream<ssl::stream<tcp::socket>> ws{ioc, ctx};
    auto ep = net::connect(beast::get_lowest_layer(ws), results);
    if (!SSL_set_tlsext_host_name(ws.next_layer().native_handle(), host.c_str()))
        throw beast::system_error(
            beast::error_code(static_cast<int>(::ERR_get_error()),
                              net::error::get_ssl_category()),
            "SSL_set_tlsext_host_name");
    ws.next_layer().handshake(ssl::stream_base::client);
    ws.handshake(host + ":" + std::to_string(ep.port()), path);
    beast::get_lowest_layer(ws).set_option(tcp::no_delay(true));
    return ws;
}

// ── PriceTracker ─────────────────────────────────────────────────────────────
PriceTracker::PriceTracker(const Config& cfg, PriceCallback cb)
    : cfg_(cfg), on_price_(std::move(cb)) {}

PriceTracker::~PriceTracker() { stop(); }

void PriceTracker::stop() {
    running_.store(false);
    int fd = ws_fd_.exchange(-1);
    if (fd >= 0) ::shutdown(fd, SHUT_RDWR);
}

void PriceTracker::run() {
    if (cfg_.wss_url.empty()) {
        std::cerr << "[PRICE_TRACKER] No WSS URL — disabled\n";
        return;
    }
    running_.store(true);
    std::cout << "[PRICE_TRACKER] Starting TOKEN_PURCHASE/SALE log subscription\n";

    while (running_.load()) {
        try {
            connect_and_subscribe();
        } catch (const std::exception& e) {
            if (running_.load()) {
                std::cerr << "[PRICE_TRACKER] " << e.what() << " — reconnecting in 2s\n";
                std::this_thread::sleep_for(std::chrono::seconds(2));
            }
        }
    }
}

void PriceTracker::connect_and_subscribe() {
    std::string host, port, path;
    parse_wss_url(cfg_.wss_url, host, port, path);

    net::io_context ioc;
    ssl::context ctx{ssl::context::tlsv12_client};
    ctx.set_default_verify_paths();

    auto ws = make_wss(ioc, ctx, host, port, path);
    ws_fd_.store(beast::get_lowest_layer(ws).native_handle());
    std::cout << "[PRICE_TRACKER] Connected — subscribing to PROXY_MANAGER trade logs\n";

    json sub = {
        {"jsonrpc", "2.0"},
        {"id", 10},
        {"method", "eth_subscribe"},
        {"params", {
            "logs",
            {
                {"address", cfg_.proxy_manager},
                {"topics", json::array({
                    json::array({TOPIC_TOKEN_PURCHASE, TOPIC_TOKEN_SALE})
                })}
            }
        }}
    };
    ws.write(net::buffer(sub.dump()));

    beast::flat_buffer buf;
    ws.read(buf);
    auto resp = json::parse(beast::buffers_to_string(buf.data()), nullptr, false);
    buf.consume(buf.size());
    if (resp.contains("error"))
        throw std::runtime_error("Subscription failed: " + resp["error"].dump());
    std::cout << "[PRICE_TRACKER] Subscribed\n";

    while (running_.load()) {
        buf.clear();
        ws.read(buf);

        auto msg = json::parse(beast::buffers_to_string(buf.data()), nullptr, false);
        if (!msg.contains("params")) continue;
        auto& result = msg["params"]["result"];
        if (!result.is_object()) continue;

        auto& topics_json = result["topics"];
        if (!topics_json.is_array() || topics_json.empty()) continue;

        std::string topic0 = topics_json[0].is_string() ? topics_json[0].get<std::string>() : "";
        std::string data   = result.value("data", "");

        handle_log(topic0, data);
    }

    ws_fd_.store(-1);
    ws.close(websocket::close_code::normal);
}

void PriceTracker::handle_log(const std::string& topic0, const std::string& data) {
    bool is_sell = (topic0 == TOPIC_TOKEN_SALE);
    if (!is_sell && topic0 != TOPIC_TOKEN_PURCHASE) return;

    // All params are non-indexed → all in data
    // word[0]=token, word[1]=actor, word[2]=requestId, word[3]=tokensOut/tokensIn,
    // word[4]=bnbIn/bnbOut, word[5]=fee, word[6]=tokenReserve, word[7]=totalFunds
    std::string raw(hex::strip_0x(data));
    if (raw.size() < 8 * 64) return;

    std::string token = "0x" + hex::lowercase(raw.substr(24, 40));   // word 0, last 40 chars
    std::string actor = "0x" + hex::lowercase(raw.substr(64+24, 40));// word 1, last 40 chars

    double tokens_amount  = word_to_double(raw, 192);  // word 3 (tokensOut or tokensIn)
    double bnb_amount     = word_to_double(raw, 256);  // word 4 (bnbIn or bnbOut)
    double token_reserve  = word_to_double(raw, 384);  // word 6
    double total_funds    = word_to_double(raw, 448);  // word 7

    if (token_reserve <= 0.0) return;
    double price_bnb = total_funds / token_reserve;

    if (on_price_) on_price_(token, price_bnb, tokens_amount, bnb_amount, is_sell, actor);
}

} // namespace snipe
