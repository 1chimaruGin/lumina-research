#pragma once

#include "types.hpp"
#include "config.hpp"

#include <boost/beast/core.hpp>
#include <boost/beast/http.hpp>
#include <boost/asio/ip/tcp.hpp>
#include <boost/asio/signal_set.hpp>

#include <functional>
#include <memory>

namespace beast = boost::beast;
namespace http = beast::http;
namespace net = boost::asio;
using tcp = net::ip::tcp;

namespace snipe {

using OnTradeCallback = std::function<void(const TokenPurchaseEvent&)>;

class HttpSession : public std::enable_shared_from_this<HttpSession> {
public:
    HttpSession(tcp::socket socket, OnTradeCallback cb, const Config& cfg);
    void run();

private:
    beast::tcp_stream stream_;
    beast::flat_buffer buffer_{8192};
    http::request<http::string_body> req_;
    OnTradeCallback on_trade_;
    const Config& cfg_;

    void do_read();
    void handle_request();
    void process_webhook(const std::string& body);
    void send_response(unsigned status, std::string body_str);
};

class WebhookServer {
public:
    WebhookServer(const Config& cfg, OnTradeCallback cb);
    void run();

private:
    const Config& cfg_;
    OnTradeCallback on_trade_;
    net::io_context ioc_;
    tcp::acceptor acceptor_;
    net::signal_set signals_;

    void do_accept();
};

}  // namespace snipe
