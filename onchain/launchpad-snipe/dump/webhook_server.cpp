#include "webhook_server.hpp"

#include <nlohmann/json.hpp>
#include <iostream>

using json = nlohmann::json;

namespace snipe {

// ── HttpSession ──────────────────────────────────────────────

HttpSession::HttpSession(tcp::socket socket, OnTradeCallback cb, const Config& cfg)
    : stream_(std::move(socket)), on_trade_(std::move(cb)), cfg_(cfg) {}

void HttpSession::run() { do_read(); }

void HttpSession::do_read() {
    auto self = shared_from_this();
    http::async_read(stream_, buffer_, req_,
        [self](beast::error_code ec, std::size_t) {
            if (ec) return;
            self->handle_request();
        });
}

void HttpSession::handle_request() {
    auto target = std::string(req_.target());

    if (req_.method() == http::verb::get && target == "/health") {
        send_response(200, R"({"status":"ok"})");
        return;
    }

    if (req_.method() == http::verb::post && target == "/webhook") {
        send_response(200, R"({"status":"received"})");
        process_webhook(req_.body());
        return;
    }

    send_response(404, R"({"error":"not found"})");
}

void HttpSession::process_webhook(const std::string& body) {
    Timer t;
    try {
        auto data = json::parse(body, nullptr, false);
        if (data.is_discarded() || !data.contains("trades")) return;

        auto& trades = data["trades"];
        if (!trades.is_array()) return;

        for (auto& trade : trades) {
            if (!trade.contains("logs") || !trade["logs"].is_array()) continue;

            for (auto& log : trade["logs"]) {
                if (log.contains("error")) continue;

                TokenPurchaseEvent evt;
                evt.received_at     = std::chrono::steady_clock::now();
                evt.source          = SignalSource::WEBHOOK;
                evt.tx_hash         = trade.value("transactionHash", "");
                evt.block_timestamp = trade.value("blockTimestamp", uint64_t(0));
                evt.token           = log.value("token", "");
                evt.buyer           = log.value("buyer", "");
                evt.price           = log.value("price", "0");
                evt.amount          = log.value("amount", "0");
                evt.cost            = log.value("cost", "0");
                evt.fee             = log.value("fee", "0");
                evt.offers          = log.value("offers", "0");
                evt.funds           = log.value("funds", "0");

                if (trade.contains("blockNumber")) {
                    auto bn = trade["blockNumber"].get<std::string>();
                    try {
                        evt.block_number = std::stoull(bn, nullptr, 16);
                    } catch (...) {
                        evt.block_number = 0;
                    }
                }

                if (cfg_.timing) {
                    std::cout << "[WEBHOOK] Parsed in " << t.elapsed_us() << " μs\n";
                }

                on_trade_(evt);
            }
        }
    } catch (const std::exception& e) {
        std::cerr << "[WEBHOOK] Parse error: " << e.what() << "\n";
    }
}

void HttpSession::send_response(unsigned status, std::string body_str) {
    auto res = std::make_shared<http::response<http::string_body>>(
        static_cast<http::status>(status), req_.version());
    res->set(http::field::server, "launchpad-snipe");
    res->set(http::field::content_type, "application/json");
    res->body() = std::move(body_str);
    res->prepare_payload();
    res->keep_alive(req_.keep_alive());

    auto self = shared_from_this();
    http::async_write(stream_, *res,
        [self, res](beast::error_code ec, std::size_t) {
            self->stream_.socket().shutdown(tcp::socket::shutdown_send, ec);
        });
}

// ── WebhookServer ────────────────────────────────────────────

WebhookServer::WebhookServer(const Config& cfg, OnTradeCallback cb)
    : cfg_(cfg), on_trade_(std::move(cb)),
      ioc_(1),
      acceptor_(ioc_),
      signals_(ioc_, SIGINT, SIGTERM)
{}

void WebhookServer::run() {
    signals_.async_wait([this](beast::error_code, int sig) {
        std::cout << "\n[SERVER] Signal " << sig << " — shutting down\n";
        ioc_.stop();
    });

    auto ep = tcp::endpoint(tcp::v4(), cfg_.server_port);
    acceptor_.open(ep.protocol());
    acceptor_.set_option(net::socket_base::reuse_address(true));
    acceptor_.bind(ep);
    acceptor_.listen(net::socket_base::max_listen_connections);

    std::cout << "[SERVER] Listening on port " << cfg_.server_port << "\n"
              << "[SERVER] Webhook URL: http://localhost:" << cfg_.server_port << "/webhook\n"
              << "[SERVER] Health:      http://localhost:" << cfg_.server_port << "/health\n"
              << "[SERVER] Press Ctrl+C to stop\n\n";

    do_accept();
    ioc_.run();

    std::cout << "[SERVER] Stopped\n";
}

void WebhookServer::do_accept() {
    acceptor_.async_accept(
        [this](beast::error_code ec, tcp::socket socket) {
            if (ec) {
                if (ec != net::error::operation_aborted)
                    std::cerr << "[SERVER] Accept error: " << ec.message() << "\n";
                return;
            }
            socket.set_option(tcp::no_delay(true));
            std::make_shared<HttpSession>(
                std::move(socket), on_trade_, cfg_)->run();
            do_accept();
        });
}

}  // namespace snipe
