"""
wss_listener.py — background WSS thread that subscribes to four.meme PROXY_MANAGER
PURCHASE+SALE logs and pushes them into a thread-safe queue. Uses websocket-client
(sync) and reconnects with exponential backoff. Falls back to a backup WSS URL.

The live trader drains the queue on each tick instead of calling eth_getLogs.
This brings KOL-detection latency from ~5s avg (10s polling) to ~0.5s avg.

Usage:
    listener = WSSListener(primary_url, backup_url, address, topics_or)
    listener.start()
    ...
    while True:
        events = listener.drain()  # list of raw log dicts
        ...
    listener.stop()
"""
from __future__ import annotations
import json
import threading
import time
import queue
from typing import Optional

try:
    import websocket  # websocket-client
except ImportError:
    websocket = None


class WSSListener:
    def __init__(self, primary_url: str, backup_url: Optional[str],
                 address: str, topics_or: list[str],
                 reconnect_max_s: int = 30, on_event_count=None):
        if websocket is None:
            raise RuntimeError("websocket-client not installed; pip install websocket-client")
        self.urls = [u for u in (primary_url, backup_url) if u]
        if not self.urls:
            raise ValueError("WSSListener: no WSS URLs given")
        self.address = address.lower()
        # eth_subscribe expects topics as `[[topic1, topic2]]` for OR-of-topic0
        self.topics = [[t.lower() for t in topics_or]]
        self._q: queue.Queue = queue.Queue(maxsize=10000)
        self._stop_evt = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.connected = False
        self.last_event_ts: float = 0.0
        self.reconnects = 0
        self.events_received = 0
        self._reconnect_max_s = reconnect_max_s
        self._on_event_count = on_event_count

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop_evt.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="wss-listener")
        self._thread.start()

    def stop(self):
        self._stop_evt.set()
        if self._thread:
            self._thread.join(timeout=5)

    def drain(self) -> list[dict]:
        out = []
        while True:
            try:
                out.append(self._q.get_nowait())
            except queue.Empty:
                break
        return out

    # ── internal ────────────────────────────────────────────────────────────

    def _run(self):
        backoff = 1
        url_idx = 0
        while not self._stop_evt.is_set():
            url = self.urls[url_idx % len(self.urls)]
            try:
                self._stream(url)
                # clean exit: reset backoff
                backoff = 1
            except Exception as e:
                self.connected = False
                self.reconnects += 1
                print(f"[wss] error on {url[:60]}…: {e} — reconnect in {backoff}s", flush=True)
                # rotate to backup on persistent failure
                if backoff >= 5:
                    url_idx += 1
                if self._stop_evt.wait(backoff):
                    break
                backoff = min(self._reconnect_max_s, backoff * 2)

    def _stream(self, url: str):
        ws = websocket.create_connection(url, timeout=15)
        self.connected = True
        try:
            sub_msg = {
                "jsonrpc": "2.0", "id": 1, "method": "eth_subscribe",
                "params": ["logs", {"address": self.address, "topics": self.topics}],
            }
            ws.send(json.dumps(sub_msg))
            ack = json.loads(ws.recv())
            if "result" not in ack:
                raise RuntimeError(f"subscribe rejected: {ack}")
            print(f"[wss] subscribed (sub_id={ack['result']}) — {url[:60]}…", flush=True)

            ws.settimeout(45)  # if no events in 45s, ping to verify
            while not self._stop_evt.is_set():
                try:
                    raw = ws.recv()
                except websocket.WebSocketTimeoutException:
                    # Send a JSON-RPC ping (eth_blockNumber); if it fails the outer loop reconnects
                    ws.send(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "eth_blockNumber"}))
                    pong = ws.recv()
                    _ = json.loads(pong)
                    continue
                msg = json.loads(raw)
                if msg.get("method") != "eth_subscription":
                    continue
                log = msg["params"]["result"]
                self.last_event_ts = time.time()
                self.events_received += 1
                try:
                    self._q.put_nowait(log)
                except queue.Full:
                    # drop oldest to keep recent (shouldn't happen in normal load)
                    try: self._q.get_nowait()
                    except queue.Empty: pass
                    self._q.put_nowait(log)
                if self._on_event_count is not None:
                    self._on_event_count(self.events_received)
        finally:
            try: ws.close()
            except Exception: pass
            self.connected = False
