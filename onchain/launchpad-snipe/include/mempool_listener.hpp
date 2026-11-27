#pragma once

#include "config.hpp"
#include "token_registry.hpp"
#include "types.hpp"

#include <functional>
#include <atomic>
#include <mutex>
#include <condition_variable>
#include <memory>
#include <string>

namespace snipe {

// Called when a KOL's pending swap() is detected buying a watched token.
using OnKolSignalCallback = std::function<void(const PendingTx& ptx,
                                               const std::string& token,
                                               const TokenEntry& entry)>;

// Opaque connection state — defined in .cpp to keep Beast headers out of this header.
struct MempoolConn;

class MempoolListener {
public:
    MempoolListener(const Config& cfg, TokenRegistry& registry, OnKolSignalCallback cb);
    ~MempoolListener();

    MempoolListener(const MempoolListener&) = delete;
    MempoolListener& operator=(const MempoolListener&) = delete;

    void run();
    void stop();
    bool is_running() const { return running_.load(); }

    // Called by DevMonitor the instant a token enters the watch window.
    // Wakes the mempool thread with 0ms delay.
    void notify();

private:
    const Config&       cfg_;
    TokenRegistry&      registry_;
    OnKolSignalCallback on_signal_;
    std::atomic<bool>   running_{false};
    std::atomic<int>    ws_fd_{-1};       // raw fd — closed in stop() to unblock ws.read()

    // Persistent TLS connection — kept alive between watch windows.
    // Pays TLS handshake once at startup; each window only pays eth_subscribe (~100ms).
    std::unique_ptr<MempoolConn> conn_;

    // Condition variable — replaces 50ms polling loop.
    std::mutex              cv_mtx_;
    std::condition_variable cv_;

    void ensure_connected();           // idempotent — no-op if already alive
    void subscribe_window();           // eth_subscribe → read loop → eth_unsubscribe
    std::string find_watched_token(const std::string& input) const;
};

}  // namespace snipe
