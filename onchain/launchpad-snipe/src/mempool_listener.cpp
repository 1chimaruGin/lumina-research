#include "mempool_listener.hpp"
#include "calldata_utils.hpp"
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

namespace beast     = boost::beast;
namespace websocket = beast::websocket;
namespace net       = boost::asio;
namespace ssl       = net::ssl;
using tcp  = net::ip::tcp;
using json = nlohmann::json;

namespace snipe {

// ── Persistent connection state ───────────────────────────────────────────────
// Defined here so Beast/Asio types stay out of the public header.
struct MempoolConn {
    net::io_context                                    ioc;
    ssl::context                                       ssl_ctx{ssl::context::tlsv12_client};
    websocket::stream<ssl::stream<tcp::socket>>        ws;

    MempoolConn() : ws(ioc, ssl_ctx) {
        ssl_ctx.set_default_verify_paths();
    }
};

// ── MempoolListener ───────────────────────────────────────────────────────────
MempoolListener::MempoolListener(const Config& cfg, TokenRegistry& registry,
                                 OnKolSignalCallback cb)
    : cfg_(cfg), registry_(registry), on_signal_(std::move(cb)) {}

MempoolListener::~MempoolListener() { stop(); }

void MempoolListener::stop() {
    running_.store(false);
    cv_.notify_all();
    // Interrupt blocking ws.read() in the mempool thread.
    int fd = ws_fd_.exchange(-1);
    if (fd >= 0) ::shutdown(fd, SHUT_RDWR);
}

void MempoolListener::notify() {
    cv_.notify_one();
}

// ── run() ─────────────────────────────────────────────────────────────────────
// Strategy: pay TLS handshake once at startup (pre-warm).
// Each watch window only pays eth_subscribe (~100ms round-trip).
// Between windows: connection is held open, no subscription active, ~0 CUs.
void MempoolListener::run() {
    if (cfg_.targets.empty()) {
        std::cerr << "[MEMPOOL] No KOL targets — disabled\n";
        return;
    }
    running_.store(true);

    // ── Pre-warm: pay TLS once now, not at the critical moment ───────────────
    std::cout << "[MEMPOOL] Pre-warming WSS2 (TLS handshake)...\n";
    try {
        ensure_connected();
        std::cout << "[MEMPOOL] WSS2 ready — first token will pay ~100ms (subscribe only)\n";
    } catch (const std::exception& e) {
        std::cout << "[MEMPOOL] Pre-warm failed (" << e.what()
                  << ") — will retry when first token appears\n";
    }

    while (running_.load()) {
        // ── Wait for token (instant wakeup via notify()) ──────────────────────
        {
            std::unique_lock<std::mutex> lk(cv_mtx_);
            cv_.wait(lk, [this] {
                return !running_.load() || registry_.watching_count() > 0;
            });
        }
        if (!running_.load()) break;

        // ── Ensure connection alive (may have dropped during long idle) ───────
        try {
            ensure_connected();
        } catch (const std::exception& e) {
            std::cerr << "[MEMPOOL] Connect failed: " << e.what() << " — retry 100ms\n";
            std::this_thread::sleep_for(std::chrono::milliseconds(100));
            continue;
        }

        std::cout << "[MEMPOOL] Token active — eth_subscribe\n";

        try {
            subscribe_window();
        } catch (const std::exception& e) {
            std::cerr << "[MEMPOOL] " << e.what() << " — resetting connection\n";
            ws_fd_.store(-1);
            conn_.reset();   // force fresh TLS on next window
        }

        std::cout << "[MEMPOOL] Window closed — holding WSS2 for next token\n";

        // ── Proactively reconnect now so next token pays ~0ms ─────────────────
        if (running_.load() && !conn_) {
            try { ensure_connected(); } catch (...) {}
        }
    }
}

// ── ensure_connected() ────────────────────────────────────────────────────────
// Idempotent: no-op if conn_ is already alive.
void MempoolListener::ensure_connected() {
    if (conn_) return;

    const std::string& url = cfg_.wss_url_2.empty() ? cfg_.wss_url : cfg_.wss_url_2;
    if (url.empty()) throw std::runtime_error("No WSS URL configured");

    std::string host, port, path;
    parse_wss_url(url, host, port, path);

    auto c = std::make_unique<MempoolConn>();

    tcp::resolver resolver{c->ioc};
    auto results = resolver.resolve(host, port);
    auto ep = net::connect(beast::get_lowest_layer(c->ws), results);

    if (!SSL_set_tlsext_host_name(c->ws.next_layer().native_handle(), host.c_str()))
        throw beast::system_error(
            beast::error_code(static_cast<int>(::ERR_get_error()),
                              net::error::get_ssl_category()),
            "SSL_set_tlsext_host_name");

    c->ws.next_layer().handshake(ssl::stream_base::client);
    c->ws.handshake(host + ":" + std::to_string(ep.port()), path);
    beast::get_lowest_layer(c->ws).set_option(tcp::no_delay(true));

    conn_ = std::move(c);
    ws_fd_.store(beast::get_lowest_layer(conn_->ws).native_handle());
    std::cout << "[MEMPOOL] WSS2 connected\n";
}

// ── subscribe_window() ────────────────────────────────────────────────────────
// eth_subscribe → read KOL txs → eth_unsubscribe. Connection is NOT closed.
void MempoolListener::subscribe_window() {
    auto& ws = conn_->ws;

    // eth_subscribe — full tx objects (true required; hash-only breaks detection)
    json sub = {
        {"jsonrpc", "2.0"},
        {"id", 2},
        {"method", "eth_subscribe"},
        {"params", {"newPendingTransactions", true}}
    };
    ws.write(net::buffer(sub.dump()));

    // Drain until we get the subscribe confirmation (string result).
    // Leftover messages from the previous window (pending tx notifications and the
    // unsubscribe ack {"result":true}) may arrive before our subscribe response.
    beast::flat_buffer buf;
    std::string sub_id;
    for (int drain = 0; drain < 20 && sub_id.empty(); ++drain) {
        buf.clear();
        ws.read(buf);
        auto resp = json::parse(beast::buffers_to_string(buf.data()), nullptr, false);
        buf.consume(buf.size());
        if (resp.contains("error"))
            throw std::runtime_error("eth_subscribe failed: " + resp["error"].dump());
        if (resp.contains("result") && resp["result"].is_string())
            sub_id = resp["result"].get<std::string>();
        // else: boolean unsubscribe ack or notification — skip and keep reading
    }
    if (sub_id.empty())
        throw std::runtime_error("eth_subscribe: no subscription ID received");
    std::cout << "[MEMPOOL] Subscribed (id=" << sub_id.substr(0, 10) << "...)\n";

    // ── Read loop ─────────────────────────────────────────────────────────────
    while (running_.load()) {
        if (registry_.watching_count() == 0) break;

        buf.clear();
        ws.read(buf);

        auto msg = json::parse(beast::buffers_to_string(buf.data()), nullptr, false);
        if (!msg.contains("params")) continue;
        auto& result = msg["params"]["result"];
        if (!result.is_object()) continue;  // hash-only fallback guard

        auto str = [&](const char* key, const char* def = "") -> std::string {
            if (!result.contains(key)) return def;
            const auto& v = result[key];
            return v.is_string() ? v.get<std::string>() : def;
        };

        std::string from  = str("from");
        std::string to    = str("to");
        std::string input = str("input");

        if (from.empty() || to.empty() || input.empty()) continue;

        auto from_lc = hex::lowercase(from);
        if (!cfg_.is_target(from_lc)) continue;
        if (hex::lowercase(to) != cfg_.aggregator) continue;
        if (input.size() < 10) continue;
        if (hex::lowercase(input.substr(0, 10)) != SWAP_SELECTOR_4MEME) continue;

        std::string token = find_watched_token(input);
        if (token.empty()) continue;

        TokenEntry entry;
        if (!registry_.get_entry(token, entry)) continue;

        PendingTx ptx;
        ptx.received_at    = std::chrono::steady_clock::now();
        ptx.detection_type = DetectionType::PENDING;
        ptx.hash      = str("hash");
        ptx.from      = from_lc;
        ptx.to        = hex::lowercase(to);
        ptx.input     = input;
        ptx.value     = str("value",    "0x0");
        ptx.gas_price = str("gasPrice", "0x0");
        ptx.gas       = str("gas",      "0x0");
        ptx.direction = classify_direction(input, token, ptx.value);
        if (result.contains("nonce") && result["nonce"].is_string()) {
            try { ptx.nonce = std::stoull(result["nonce"].get<std::string>(), nullptr, 16); }
            catch (...) {}
        }

        on_signal_(ptx, token, entry);
    }

    // ── eth_unsubscribe — stop traffic, hold connection ───────────────────────
    if (!sub_id.empty()) {
        try {
            json unsub = {
                {"jsonrpc", "2.0"},
                {"id", 3},
                {"method", "eth_unsubscribe"},
                {"params", {sub_id}}
            };
            ws.write(net::buffer(unsub.dump()));
            buf.clear();
            ws.read(buf);   // consume unsubscribe response
            buf.consume(buf.size());
        } catch (...) {
            conn_.reset();  // connection dead — will reconnect before next window
        }
    }
}

std::string MempoolListener::find_watched_token(const std::string& input) const {
    return scan_calldata_for_watched(input, [this](const std::string& addr) {
        return registry_.is_watching(addr);
    });
}

}  // namespace snipe
