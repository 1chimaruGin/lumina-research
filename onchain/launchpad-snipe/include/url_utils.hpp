#pragma once
// Pure WSS URL parsing — no Boost dependency, fully testable.

#include <string>

namespace snipe {

inline void parse_wss_url(const std::string& url,
                          std::string& host, std::string& port, std::string& path) {
    bool is_ssl = url.rfind("wss://", 0) == 0;
    auto stripped = url.substr(is_ssl ? 6 : 5);
    auto slash_pos = stripped.find('/');
    if (slash_pos != std::string::npos) {
        host = stripped.substr(0, slash_pos);
        path = stripped.substr(slash_pos);
    } else {
        host = stripped;
        path = "/";
    }
    auto colon = host.find(':');
    if (colon != std::string::npos) {
        port = host.substr(colon + 1);
        host = host.substr(0, colon);
    } else {
        port = is_ssl ? "443" : "80";
    }
}

}  // namespace snipe
