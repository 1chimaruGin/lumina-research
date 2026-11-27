#include "chain_listener.hpp"
#include "hex_utils.hpp"

#include <boost/beast/core.hpp>
#include <boost/beast/ssl.hpp>
#include <boost/beast/websocket.hpp>
#include <boost/beast/websocket/ssl.hpp>
#include <boost/asio/connect.hpp>
#include <boost/asio/ip/tcp.hpp>
#include <boost/asio/ssl/stream.hpp>
#include <nlohmann/json.hpp>

#include <iostream>
#include <thread>
#include <chrono>

namespace beast = boost::beast;
namespace websocket = beast::websocket;
namespace net = boost::asio;
namespace ssl = net::ssl;
using tcp = net::ip::tcp;
using json = nlohmann::json;

namespace snipe {

static constexpr char TOKEN_PURCHASE_SIG[] =
    "0x7db52723a3b2cdd6164364b3b766e65e540d7be48ffa89582956d8eaebe62942";

ChainListener::ChainListener(const Config& cfg, OnTradeCallback on_trade, OnBlockCallback on_block)
    : cfg_(cfg), on_trade_(std::move(on_trade)), on_block_(std::move(on_block)) {}

ChainListener::~ChainListener() { stop(); }

void ChainListener::stop() { running_.store(false); }

void ChainListener::run() {
    if (cfg_.wss_url.empty()) {
        std::cerr << "[CHAIN] No WSS URL configured\n";
        return;
    }
    running_.store(true);
    uint64_t backoff_ms = 500;

    while (running_.load()) {
        try {
            connect_and_subscribe();
            backoff_ms = 500;
        } catch (const std::exception& e) {
            if (running_.load()) {
                std::cerr << "[CHAIN] Error: " << e.what()
                          << ", reconnecting in " << backoff_ms << "ms...\n";
                std::this_thread::sleep_for(std::chrono::milliseconds(backoff_ms));
                backoff_ms = std::min(backoff_ms * 2, uint64_t(10000));
            }
        }
    }
}

void ChainListener::connect_and_subscribe() {
    // Parse WSS URL
    std::string url = cfg_.wss_url;
    bool is_ssl = url.rfind("wss://", 0) == 0;
    size_t prefix_len = is_ssl ? 6 : 5;
    auto stripped = url.substr(prefix_len);

    std::string host, port, path;
    auto slash_pos = stripped.find('/');
    if (slash_pos != std::string::npos) {
        host = stripped.substr(0, slash_pos);
        path = stripped.substr(slash_pos);
    } else {
        host = stripped;
        path = "/";
    }

    auto colon_pos = host.find(':');
    if (colon_pos != std::string::npos) {
        port = host.substr(colon_pos + 1);
        host = host.substr(0, colon_pos);
    } else {
        port = is_ssl ? "443" : "80";
    }

    net::io_context ioc;
    ssl::context ctx{ssl::context::tlsv12_client};
    ctx.set_default_verify_paths();

    tcp::resolver resolver{ioc};
    auto const results = resolver.resolve(host, port);

    websocket::stream<ssl::stream<tcp::socket>> ws{ioc, ctx};

    auto ep = net::connect(beast::get_lowest_layer(ws), results);

    if (!SSL_set_tlsext_host_name(ws.next_layer().native_handle(), host.c_str())) {
        throw beast::system_error(
            beast::error_code(static_cast<int>(::ERR_get_error()), net::error::get_ssl_category()),
            "SSL_set_tlsext_host_name failed");
    }
    ws.next_layer().handshake(ssl::stream_base::client);

    std::string ws_host = host + ":" + std::to_string(ep.port());
    ws.handshake(ws_host, path);

    beast::get_lowest_layer(ws).set_option(tcp::no_delay(true));
    std::cout << "[CHAIN] Connected to " << host << "\n";

    // Subscribe to logs: TokenPurchase events from the four.meme contract
    json log_filter = {
        {"address", cfg_.contract_address},
        {"topics",  {TOKEN_PURCHASE_SIG}}
    };
    json log_sub = {
        {"jsonrpc", "2.0"},
        {"id", 1},
        {"method", "eth_subscribe"},
        {"params", {"logs", log_filter}}
    };
    ws.write(net::buffer(log_sub.dump()));

    // Subscribe to newHeads for block number tracking
    json head_sub = {
        {"jsonrpc", "2.0"},
        {"id", 2},
        {"method", "eth_subscribe"},
        {"params", {"newHeads"}}
    };
    ws.write(net::buffer(head_sub.dump()));

    // Read subscription confirmations
    for (int acks = 0; acks < 2; ++acks) {
        beast::flat_buffer buf;
        ws.read(buf);
        auto resp = json::parse(beast::buffers_to_string(buf.data()), nullptr, false);
        if (resp.contains("error")) {
            throw std::runtime_error("Subscription failed: " + resp["error"].dump());
        }
        int id = resp.value("id", 0);
        std::string sub_id = resp.value("result", "");
        if (id == 1) {
            log_sub_id_ = sub_id;
            std::cout << "[CHAIN] Subscribed to TokenPurchase logs (sub=" << sub_id << ")\n";
        } else if (id == 2) {
            head_sub_id_ = sub_id;
            std::cout << "[CHAIN] Subscribed to newHeads (sub=" << sub_id << ")\n";
        }
    }

    // Read loop
    beast::flat_buffer buffer;
    while (running_.load()) {
        buffer.clear();
        ws.read(buffer);
        auto raw = beast::buffers_to_string(buffer.data());

        auto msg = json::parse(raw, nullptr, false);
        if (msg.is_discarded() || !msg.contains("params")) continue;

        auto sub = msg["params"].value("subscription", "");
        auto& result = msg["params"]["result"];
        if (!result.is_object()) continue;

        if (sub == log_sub_id_) {
            handle_log_event(result.dump());
        } else if (sub == head_sub_id_) {
            handle_new_head(result.dump());
        }
    }

    ws.close(websocket::close_code::normal);
}

void ChainListener::handle_new_head(const std::string& header_json) {
    auto hdr = json::parse(header_json, nullptr, false);
    if (hdr.is_discarded()) return;
    auto num_hex = hdr.value("number", "");
    if (num_hex.empty()) return;
    try {
        uint64_t block = std::stoull(num_hex, nullptr, 16);
        on_block_(block);
    } catch (...) {}
}

void ChainListener::handle_log_event(const std::string& log_json) {
    Timer t;
    auto log = json::parse(log_json, nullptr, false);
    if (log.is_discarded()) return;

    auto data_hex = log.value("data", "");
    auto block_hex = log.value("blockNumber", "");
    auto tx_hash = log.value("transactionHash", "");

    if (data_hex.size() < 2 + 8 * 64) return;

    TokenPurchaseEvent evt;
    if (!decode_token_purchase(data_hex, block_hex, tx_hash, evt)) return;

    // Filter: only fire for tracked targets
    if (!cfg_.is_target(evt.buyer)) return;

    if (cfg_.timing) {
        std::cout << "[CHAIN] TokenPurchase decoded in " << t.elapsed_us() << " us\n";
    }

    on_trade_(evt);
}

bool ChainListener::decode_token_purchase(const std::string& data_hex,
                                           const std::string& block_number_hex,
                                           const std::string& tx_hash,
                                           TokenPurchaseEvent& evt) {
    // data layout: 8 x 32-byte ABI words (non-indexed)
    //   [0] token   (address, lower 20 bytes)
    //   [1] buyer   (address, lower 20 bytes)
    //   [2] price   (uint256)
    //   [3] amount  (uint256)
    //   [4] cost    (uint256)
    //   [5] fee     (uint256)
    //   [6] offers  (uint256)
    //   [7] funds   (uint256)

    auto d = std::string_view(data_hex);
    if (d.size() >= 2 && d[0] == '0' && (d[1] == 'x' || d[1] == 'X'))
        d = d.substr(2);

    if (d.size() < 8 * 64) return false;

    auto extract_addr = [&](int word) -> std::string {
        size_t start = word * 64 + 24;
        std::string addr = "0x";
        addr.append(d.data() + start, 40);
        for (auto& c : addr) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
        return addr;
    };

    auto extract_uint_decimal = [&](int word) -> std::string {
        size_t start = word * 64;
        std::string_view hex_word(d.data() + start, 64);
        return hex::hex_to_decimal(hex_word);
    };

    evt.received_at     = std::chrono::steady_clock::now();
    evt.source          = SignalSource::WEBHOOK;  // WSS logs are post-confirmation like webhook
    evt.tx_hash         = tx_hash;
    evt.token           = extract_addr(0);
    evt.buyer           = extract_addr(1);
    evt.price           = extract_uint_decimal(2);
    evt.amount          = extract_uint_decimal(3);
    evt.cost            = extract_uint_decimal(4);
    evt.fee             = extract_uint_decimal(5);
    evt.offers          = extract_uint_decimal(6);
    evt.funds           = extract_uint_decimal(7);

    evt.block_number = 0;
    if (!block_number_hex.empty()) {
        try { evt.block_number = std::stoull(block_number_hex, nullptr, 16); } catch (...) {}
    }

    // WSS log events don't carry a block timestamp; set to 0 and let main fill it
    evt.block_timestamp = 0;

    return true;
}

}  // namespace snipe
