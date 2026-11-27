#include "dev_monitor.hpp"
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
#include <vector>
#include <string>

namespace beast     = boost::beast;
namespace websocket = beast::websocket;
namespace net       = boost::asio;
namespace ssl       = net::ssl;
using tcp  = net::ip::tcp;
using json = nlohmann::json;

// TOKEN_CREATE event topics (from bsc-analyzer/include/lumina/fourmeme/constants.h)
// Current ABI (2025-Q4+): creator/token NOT indexed — both in data word[0]/word[1]
static constexpr const char* TOPIC_TOKEN_CREATE =
    "0x396d5e902b675b032348d3d2e9517ee8f0c4a926603fbc075d3d282ff00cad20";
// Legacy ABI: creator=topics[1] (indexed), token=topics[2] (indexed)
static constexpr const char* TOPIC_TOKEN_CREATE_LEGACY =
    "0x589f95642efe902cf4021543f39840e7f9cecd61430e908f946dda4ffef3a29f";

namespace snipe {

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

// ── DevMonitor ────────────────────────────────────────────────────────────────
DevMonitor::DevMonitor(const Config& cfg, TokenRegistry& registry,
                       std::function<void()> on_token_added)
    : cfg_(cfg), registry_(registry), on_token_added_(std::move(on_token_added)) {}

DevMonitor::~DevMonitor() { stop(); }

void DevMonitor::stop() {
    running_.store(false);
    // Interrupt blocking ws.read() in the dev thread.
    int fd = ws_fd_.exchange(-1);
    if (fd >= 0) ::shutdown(fd, SHUT_RDWR);
}

void DevMonitor::run() {
    if (cfg_.wss_url.empty()) {
        std::cerr << "[DEV_MONITOR] No WSS URL — disabled\n";
        return;
    }
    if (cfg_.dev_wallets.empty()) {
        std::cerr << "[DEV_MONITOR] No dev wallets — disabled\n";
        return;
    }
    running_.store(true);
    std::cout << "[DEV_MONITOR] Watching " << cfg_.dev_wallets.size()
              << " magnetic dev(s) via eth_subscribe(logs)\n";
    while (running_.load()) {
        try {
            connect_and_subscribe();
        } catch (const std::exception& e) {
            if (running_.load()) {
                std::cerr << "[DEV_MONITOR] " << e.what() << " — reconnecting in 2s\n";
                std::this_thread::sleep_for(std::chrono::seconds(2));
            }
        }
    }
}

void DevMonitor::connect_and_subscribe() {
    std::string host, port, path;
    parse_wss_url(cfg_.wss_url, host, port, path);

    net::io_context ioc;
    ssl::context ctx{ssl::context::tlsv12_client};
    ctx.set_default_verify_paths();

    auto ws = make_wss(ioc, ctx, host, port, path);
    ws_fd_.store(beast::get_lowest_layer(ws).native_handle());
    std::cout << "[DEV_MONITOR] Connected — subscribing to TOKEN_CREATE logs\n";

    // Subscribe: both current and legacy ABI topics
    json sub = {
        {"jsonrpc", "2.0"},
        {"id", 1},
        {"method", "eth_subscribe"},
        {"params", {
            "logs",
            {
                {"address", cfg_.proxy_manager},
                {"topics", json::array({
                    json::array({TOPIC_TOKEN_CREATE, TOPIC_TOKEN_CREATE_LEGACY})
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

    std::cout << "[DEV_MONITOR] Subscribed to PROXY_MANAGER TOKEN_CREATE logs\n";

    while (running_.load()) {
        buf.clear();
        ws.read(buf);

        auto msg = json::parse(beast::buffers_to_string(buf.data()), nullptr, false);
        if (!msg.contains("params")) continue;
        auto& result = msg["params"]["result"];
        if (!result.is_object()) continue;

        // Extract topics array
        auto& topics_json = result["topics"];
        if (!topics_json.is_array() || topics_json.empty()) continue;

        std::vector<std::string> topics;
        for (auto& t : topics_json)
            topics.push_back(t.is_string() ? t.get<std::string>() : "");

        std::string data = result.value("data", "");
        std::string topic0 = topics[0];

        handle_log(topic0, data, topics);
    }

    ws_fd_.store(-1);
    ws.close(websocket::close_code::normal);
}

void DevMonitor::handle_log(const std::string& topic0,
                            const std::string& data,
                            const std::vector<std::string>& topics) {
    std::string creator, token;

    if (topic0 == TOPIC_TOKEN_CREATE_LEGACY) {
        // Legacy: creator=topics[1], token=topics[2] (both indexed, padded to 32 bytes)
        if (topics.size() < 3) return;
        // Lower 20 bytes = last 40 hex chars of the 66-char topic (0x + 64 hex)
        std::string t1(hex::strip_0x(topics[1]));
        std::string t2(hex::strip_0x(topics[2]));
        if (t1.size() < 40 || t2.size() < 40) return;
        creator = "0x" + hex::lowercase(t1.substr(t1.size() - 40));
        token   = "0x" + hex::lowercase(t2.substr(t2.size() - 40));

    } else if (topic0 == TOPIC_TOKEN_CREATE) {
        // Current ABI: creator=word[0], token=word[1] in data (both non-indexed)
        std::string raw(hex::strip_0x(data));
        if (raw.size() < 128) return;  // need at least 2 words
        // word[0] = creator address (lower 20 bytes = last 40 chars)
        creator = "0x" + hex::lowercase(raw.substr(24, 40));
        // word[1] = token address
        token   = "0x" + hex::lowercase(raw.substr(64 + 24, 40));

    } else {
        return;
    }

    // Filter: creator must be a magnetic dev
    if (!cfg_.is_dev(creator)) return;

    std::string dev_name = cfg_.dev_name_for(creator);
    int         dev_rank = cfg_.dev_rank_for(creator);

    registry_.add(token, creator, dev_name, dev_rank);
    if (on_token_added_) on_token_added_();  // wake mempool thread immediately
    std::cout << "[DEV_MONITOR] TOKEN_CREATE  token=" << token.substr(0, 12) << "..."
              << "  dev=" << dev_name << "(#" << dev_rank << ")"
              << "  creator=" << creator.substr(0, 12) << "...\n";
}

}  // namespace snipe
