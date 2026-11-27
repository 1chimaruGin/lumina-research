#!/usr/bin/env python3
"""
d_mempool_watcher.py — does D submit txs to the public mempool?

This is the single question that decides whether BSC 0-block copy of D is
viable. If D's pending txs appear in the public mempool before inclusion,
we can build a same-block copy trader → backtest says $89/day.
If they don't, BSC retail copy is structurally capped at +1-block latency.

How it works:
  1. WSS sub A: `newPendingTransactions` (pending tx hash stream)
     Keep a rolling buffer of {hash: first_seen_ts} (TTL ~5 min).
  2. WSS sub B: PROXY_MANAGER PURCHASE+SALE logs (D's confirmed events).
     Same subscription pattern as live_dclone_trader.
  3. For each confirmed event where buyer/seller = D:
       - hash = log.tx_hash
       - confirm_ts = now()
       - look up hash in pending_buffer
         → present:  PUBLIC MEMPOOL CONFIRMED (lead_time = confirm_ts - first_seen_ts)
         → absent:   either PRIVATE RPC or we missed the pending notification
  4. Hourly summary printed; CSV row written per confirmed D tx.

Output:
  research/2026-05-12_d_mempool/log.txt
  research/2026-05-12_d_mempool/confirmed_d_txs.csv
"""
import json
import os
import sys
import time
import threading
import signal
from datetime import datetime, timezone, timedelta
from pathlib import Path
from collections import deque, defaultdict

import websocket  # websocket-client

sys.path.insert(0, "/home/kyi/LuminaV2/onchain/launchpad-snipe/tools")

# ─── Config ─────────────────────────────────────────────────────────────
D_WALLET       = "0x2ce9d43d1cba6ae31d7f07bfe0098dfa2d833373"
D_WALLET_TOPIC = "0x" + ("0" * 24) + D_WALLET[2:]  # padded for log topics

PROXY_MANAGER  = "0x5c952063c7fc8610ffdb798152d69f0b9550762b"
# PURCHASE topic from four.meme proxy
TOPIC_PURCHASE = "0x7db52723a3b2cdd6164364b3b766e65e540d7be48ffa89582956d8eaebe62942"
TOPIC_SALE     = "0x0a5575b3648bae2210cee56bf33254cc1ddfbc7bf637c0af2ac18b14fb1bae19"

PENDING_TTL_S  = 600       # keep pending hashes for 10 min
HEARTBEAT_S    = 300       # print summary every 5 min
OUT_DIR        = Path("/home/kyi/LuminaV2/onchain/research/2026-05-12_d_mempool")
OUT_DIR.mkdir(parents=True, exist_ok=True)
CSV_PATH       = OUT_DIR / "confirmed_d_txs.csv"
LOG_PATH       = OUT_DIR / "log.txt"


def load_env():
    env = {}
    p = Path("/home/kyi/LuminaV2/onchain/launchpad-snipe/.env")
    if p.exists():
        for line in p.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line: continue
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip()
    return env


def now_ms():
    return int(time.time() * 1000)


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


# ─── State ──────────────────────────────────────────────────────────────
class State:
    def __init__(self):
        self.lock = threading.Lock()
        # pending_hashes: hash → first_seen_ms
        self.pending_hashes: dict[str, int] = {}
        # Rolling list of (ts_ms, hash) for TTL pruning
        self.pending_log: deque = deque()
        # Stats
        self.n_pending_received = 0
        self.n_confirmed_d = 0
        self.n_proxy_events_received = 0   # ALL PROXY events (any actor)
        self.n_seen_in_pending = 0
        self.n_not_seen = 0
        self.lead_times_ms: list[int] = []
        self.start_ts = time.time()

    def add_pending(self, h: str):
        ts = now_ms()
        with self.lock:
            if h not in self.pending_hashes:
                self.pending_hashes[h] = ts
                self.pending_log.append((ts, h))
                self.n_pending_received += 1

    def prune_pending(self):
        cutoff = now_ms() - PENDING_TTL_S * 1000
        with self.lock:
            while self.pending_log and self.pending_log[0][0] < cutoff:
                ts, h = self.pending_log.popleft()
                # only remove if same ts (not refreshed)
                if self.pending_hashes.get(h) == ts:
                    del self.pending_hashes[h]

    def check_confirmed(self, h: str) -> tuple[bool, int | None]:
        """Was this hash seen in pending? Returns (yes/no, lead_time_ms)."""
        with self.lock:
            ts = self.pending_hashes.get(h)
            if ts is not None:
                self.n_seen_in_pending += 1
                lead = now_ms() - ts
                self.lead_times_ms.append(lead)
                return (True, lead)
            else:
                self.n_not_seen += 1
                return (False, None)


state = State()


def log_line(msg: str):
    line = f"[{now_iso()}] {msg}"
    print(line, flush=True)
    with open(LOG_PATH, "a") as f:
        f.write(line + "\n")


# ─── WSS workers ────────────────────────────────────────────────────────
def pending_watcher_thread(wss_url: str, stop_evt: threading.Event):
    """Subscribe to newPendingTransactions. Stream of tx hashes."""
    backoff = 1
    while not stop_evt.is_set():
        try:
            log_line(f"[pending] connecting to {wss_url[:60]}…")
            ws = websocket.create_connection(wss_url, timeout=20)
            ws.settimeout(300)  # 5min — pending stream is busy but allow idle
            ws.send(json.dumps({"jsonrpc": "2.0", "id": 1,
                                "method": "eth_subscribe",
                                "params": ["newPendingTransactions"]}))
            ack = json.loads(ws.recv())
            if "error" in ack:
                raise RuntimeError(f"pending subscribe rejected: {ack['error']}")
            log_line(f"[pending] subscribed sub_id={ack.get('result', '')}")
            backoff = 1

            while not stop_evt.is_set():
                try:
                    msg = ws.recv()
                except (websocket.WebSocketTimeoutException, TimeoutError):
                    # Idle timeout — send a ping to keep alive
                    try: ws.ping(); continue
                    except Exception: break
                if not msg:
                    continue
                try:
                    data = json.loads(msg)
                    params = data.get("params", {})
                    result = params.get("result")
                    if isinstance(result, str) and result.startswith("0x"):
                        state.add_pending(result.lower())
                except Exception:
                    continue
        except Exception as e:
            log_line(f"[pending] disconnected: {e} (retry in {backoff}s)")
            stop_evt.wait(backoff)
            backoff = min(60, backoff * 2)


def d_confirmed_watcher_thread(wss_url: str, stop_evt: threading.Event):
    """Subscribe to ALL PROXY_MANAGER PURCHASE+SALE events; filter D client-side.

    The buyer/seller address is in the event `data` (word index 1), NOT in
    `topics` — so server-side filtering by topic1 was broken. Now we receive
    every four.meme trade event (~0.3/sec on BSC) and check actor == D.
    """
    backoff = 1
    while not stop_evt.is_set():
        try:
            log_line(f"[d-confirmed] connecting to {wss_url[:60]}…")
            ws = websocket.create_connection(wss_url, timeout=20)
            ws.send(json.dumps({
                "jsonrpc": "2.0", "id": 1, "method": "eth_subscribe",
                "params": ["logs", {
                    "address": PROXY_MANAGER,
                    "topics": [[TOPIC_PURCHASE, TOPIC_SALE]],
                }],
            }))
            ack = json.loads(ws.recv())
            if "error" in ack:
                raise RuntimeError(f"d-confirmed subscribe rejected: {ack['error']}")
            ws.settimeout(45)  # 45s — send eth_blockNumber ping if idle
            log_line(f"[d-confirmed] subscribed sub_id={ack.get('result', '')} "
                     f"(client-side filter on actor=D)")
            if not CSV_PATH.exists():
                with open(CSV_PATH, "w") as f:
                    f.write("ts_utc,tx_hash,topic0,block,actor,token,quote_in_wei,in_public_mempool,lead_time_ms\n")
            backoff = 1

            while not stop_evt.is_set():
                try:
                    raw = ws.recv()
                except (websocket.WebSocketTimeoutException, TimeoutError):
                    # Send JSON-RPC ping to keep connection alive
                    try:
                        ws.send(json.dumps({"jsonrpc": "2.0", "id": 2,
                                            "method": "eth_blockNumber"}))
                        ws.recv()
                        continue
                    except Exception:
                        break
                if not raw:
                    continue
                try:
                    msg = json.loads(raw)
                    if msg.get("method") != "eth_subscription":
                        continue
                    log = msg["params"]["result"]
                except Exception:
                    continue

                state.n_proxy_events_received += 1
                # Parse the event: actor is at data word index 1
                data_hex = (log.get("data") or "").removeprefix("0x")
                if len(data_hex) < 8 * 64:
                    continue
                def w(i): return data_hex[i*64:(i+1)*64]
                actor_addr = "0x" + w(1)[24:].lower()
                if actor_addr != D_WALLET:
                    continue  # not D — skip silently

                txh = (log.get("transactionHash") or "").lower()
                block_hex = log.get("blockNumber") or "0x0"
                blk = int(block_hex, 16) if block_hex else 0
                topic0 = log.get("topics", [""])[0]
                token_addr = "0x" + w(0)[24:].lower()
                quote_in_wei = int(w(4), 16)
                event_type = "BUY" if topic0.lower() == TOPIC_PURCHASE.lower() else "SELL"
                if not txh:
                    continue

                state.n_confirmed_d += 1
                seen, lead = state.check_confirmed(txh)
                tag = "**IN_PUBLIC_MEMPOOL**" if seen else "not_in_pending"
                lead_str = f"lead={lead}ms" if lead is not None else ""
                qi_bnb = quote_in_wei / 1e18
                log_line(f"[D-{event_type}] tx={txh[:14]}… block={blk} "
                         f"token={token_addr[:14]}… qi={qi_bnb:.4f}BNB "
                         f"{tag} {lead_str}")
                with open(CSV_PATH, "a") as f:
                    f.write(f"{now_iso()},{txh},{topic0},{blk},{actor_addr},"
                            f"{token_addr},{quote_in_wei},"
                            f"{int(seen)},{lead if lead is not None else ''}\n")
        except Exception as e:
            log_line(f"[d-confirmed] disconnected: {e} (retry in {backoff}s)")
            stop_evt.wait(backoff)
            backoff = min(60, backoff * 2)


def heartbeat_thread(stop_evt: threading.Event):
    last = 0
    while not stop_evt.is_set():
        time.sleep(1)
        now = time.time()
        if now - last < HEARTBEAT_S:
            continue
        last = now
        state.prune_pending()
        with state.lock:
            uptime = now - state.start_ts
            seen_pct = (100 * state.n_seen_in_pending / state.n_confirmed_d
                        if state.n_confirmed_d else 0)
            median_lead = (sorted(state.lead_times_ms)[len(state.lead_times_ms)//2]
                           if state.lead_times_ms else None)
            log_line(f"[heartbeat] uptime={uptime/3600:.2f}h  "
                     f"pending_received={state.n_pending_received:,}  "
                     f"pending_buffer={len(state.pending_hashes):,}  "
                     f"proxy_events={state.n_proxy_events_received:,}  "
                     f"D_confirmed={state.n_confirmed_d}  "
                     f"in_pending={state.n_seen_in_pending}/{state.n_confirmed_d} ({seen_pct:.1f}%)  "
                     f"median_lead={median_lead}ms")


def main():
    env = load_env()
    # Hybrid: publicnode delivers `newPendingTransactions` reliably (verified)
    # but SILENTLY DROPS filtered log subscriptions (verified — 0 events in 12h).
    # QuickNode delivers filtered logs correctly. Use both.
    pending_url   = os.environ.get("PENDING_WSS_URL")   or "wss://bsc-rpc.publicnode.com"
    confirmed_url = (os.environ.get("CONFIRMED_WSS_URL")
                     or env.get("QUICKNODE_BSC_WSS_URL")
                     or pending_url)

    log_line("=" * 70)
    log_line(f"D-mempool-watcher starting. D wallet: {D_WALLET}")
    log_line(f"  Pending stream WSS:   {pending_url}")
    log_line(f"  Confirmed-D stream:   {confirmed_url[:75]}")
    log_line(f"  Output: {OUT_DIR}")
    log_line("=" * 70)

    stop_evt = threading.Event()
    def handle_sig(*_):
        log_line("[shutdown] signal received")
        stop_evt.set()
    signal.signal(signal.SIGINT, handle_sig)
    signal.signal(signal.SIGTERM, handle_sig)

    threads = [
        threading.Thread(target=pending_watcher_thread, args=(pending_url, stop_evt), daemon=True),
        threading.Thread(target=d_confirmed_watcher_thread, args=(confirmed_url, stop_evt), daemon=True),
        threading.Thread(target=heartbeat_thread, args=(stop_evt,), daemon=True),
    ]
    for t in threads:
        t.start()

    while not stop_evt.is_set():
        time.sleep(1)

    log_line("[shutdown] final summary:")
    state.prune_pending()
    with state.lock:
        seen_pct = (100 * state.n_seen_in_pending / state.n_confirmed_d
                    if state.n_confirmed_d else 0)
        median_lead = (sorted(state.lead_times_ms)[len(state.lead_times_ms)//2]
                       if state.lead_times_ms else None)
        log_line(f"  total D confirmed: {state.n_confirmed_d}")
        log_line(f"  seen in pending:  {state.n_seen_in_pending} ({seen_pct:.1f}%)")
        log_line(f"  median lead time: {median_lead}ms")
        log_line(f"  pending received: {state.n_pending_received:,}")


if __name__ == "__main__":
    main()
