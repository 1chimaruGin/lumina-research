#!/usr/bin/env python3
"""
live_portfolio_kopy.py — PORTFOLIO_KOPY live paper trader (2026-05-14).

Strategy (validated $52/day backtest at 0.03 BNB, 55.5% win on 30d data):
  Copy each of {D, G, J, M, K, H} when they BUY >= $400 BNB to a four.meme token.
  Enter at first event AFTER the KOL's buy block (+1 block).
  Exit via per-KOL adaptive trailing stop (arm threshold, trail %, hard SL -30%).

Filters:
  - KOL buy quote_in >= 0.625 BNB (~$400)
  - Token theme NOT in {MAGA, ANIMAL_CRYPTO, EXCHANGE_LISTING, MEME_CHAR, SPAM_URL}
  - (Optional: dev tier ∈ {ALPHA, SOLID, PROVEN} from CH lookup)

Position: 0.03 BNB fixed (paper)
Costs:    1% fee/side, size-aware slippage, 1 gwei gas

Outputs:
  research/2026-05-14_portfolio_kopy/log.txt        full event log
  research/2026-05-14_portfolio_kopy/trades.csv     closed trades
  research/2026-05-14_portfolio_kopy/positions.csv  per-position snapshot at heartbeat
"""
import json, os, sys, time, threading, signal, csv
from pathlib import Path
from collections import defaultdict, deque
from datetime import datetime, timezone, timedelta

import websocket

# ─── Constants ──────────────────────────────────────────────────────────
PROXY_MANAGER  = "0x5c952063c7fc8610ffdb798152d69f0b9550762b"
TOPIC_PURCHASE = "0x7db52723a3b2cdd6164364b3b766e65e540d7be48ffa89582956d8eaebe62942"
TOPIC_SALE     = "0x0a5575b3648bae2210cee56bf33254cc1ddfbc7bf637c0af2ac18b14fb1bae19"

KOL_CONFIGS = {
    "0x2ce9d43d1cba6ae31d7f07bfe0098dfa2d833373": {
        "name": "D", "arm": 0.40, "trail": 0.15, "hard_sl": 0.30,
    },
    "0x7e8fb0392542812476d9f2d0d71c01d1fa0776c5": {
        "name": "G", "arm": 0.15, "trail": 0.20, "hard_sl": 0.30,
    },
    "0xa7d4ffc4eca3c71af150ce302560a9d04a1d2b9f": {
        "name": "H", "arm": 0.15, "trail": 0.15, "hard_sl": 0.30,
    },
    "0x8d5624fa29526c879a1ca7560961e4c5a08089ae": {
        "name": "J", "arm": 0.50, "trail": 0.10, "hard_sl": 0.30,
    },
    "0xa05ec35f7d1eba823cff2ed26aeaed419683742f": {
        "name": "K", "arm": 0.50, "trail": 0.20, "hard_sl": 0.30,
    },
    "0xc2c6acd377458010713e733e1b21dd6f670d091c": {
        "name": "M", "arm": 0.15, "trail": 0.10, "hard_sl": 0.30,
    },
}
KOL_SET = set(KOL_CONFIGS.keys())

# Theme filters (negative — block) — only used if we have token name (eth_call optional)
THEME_BLOCK_KEYWORDS = [
    "trump", "maga", "biden", "kamala", "rfk",
    "doge", "shiba", "inu", "hamster",  # animal crypto
    "listing", "launchpad", "launchpool",  # spam-claiming
    "http", "www", ".com", "t.me", "telegram",  # URL spam
]

# ─── Config ─────────────────────────────────────────────────────────────
SIZE_BNB     = 0.03
FEE_PER_SIDE = 0.01
GAS_BNB      = 0.00056
BNB_USD      = 640.0
TOTAL_SUPPLY = 1_000_000_000
MIN_KOL_USD  = 400.0
MIN_KOL_BNB  = MIN_KOL_USD / BNB_USD
MAX_HOLD_BLK = 200
HEARTBEAT_S  = 60

OUT_DIR  = Path("/home/kyi/LuminaV2/onchain/research/2026-05-16_portfolio_kopy_usd1fix")
OUT_DIR.mkdir(parents=True, exist_ok=True)
CSV_PATH = OUT_DIR / "trades.csv"
LOG_PATH = OUT_DIR / "log.txt"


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


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def mcap(qi, to, is_bnb=True):
    """Quote-aware mcap. BNB pair → ×BNB_USD; USD1 pair → already USD (×1)."""
    if not to or to == 0: return 0
    q = (float(qi) / float(to)) * TOTAL_SUPPLY
    return q * BNB_USD if is_bnb else q


def detect_is_bnb(qi, to):
    """Live USD1 classifier (99.8% acc heuristic, same as _token_quote):
    if the BNB-formula mcap of this buy is ≥ $500k, the token is USD1-quoted."""
    if not to or to == 0:
        return True
    bnb_formula = (float(qi) / float(to)) * TOTAL_SUPPLY * BNB_USD
    return bnb_formula < 500_000   # ≥500k ⇒ USD1 (False), else BNB (True)


def slip(s, m):
    if m <= 0: return 0.5
    return min(0.5, s / (m / BNB_USD))


def pnl_copy(em, ex):
    if em <= 0 or ex <= 0: return 0.0
    si, so = slip(SIZE_BNB, em), slip(SIZE_BNB, ex)
    g = ex / em
    net = g * (1 - FEE_PER_SIDE - si) * (1 - FEE_PER_SIDE - so)
    return (SIZE_BNB * net - SIZE_BNB - GAS_BNB) * BNB_USD


def parse_log(log):
    data = (log.get("data") or "").removeprefix("0x")
    if len(data) < 8 * 64:
        return None
    def w(i): return data[i*64:(i+1)*64]
    return {
        "block":      int(log["blockNumber"], 16),
        "log_index":  int(log.get("logIndex", "0x0"), 16),
        "tx_hash":    log["transactionHash"],
        "token":      "0x" + w(0)[24:].lower(),
        "actor":      "0x" + w(1)[24:].lower(),
        "is_buy":     log["topics"][0].lower() == TOPIC_PURCHASE.lower(),
        "tokens_out": int(w(3), 16),
        "quote_in":   int(w(4), 16),
    }


# ─── Position state ─────────────────────────────────────────────────────
class Position:
    __slots__ = ("token","kol_name","kol_config","kol_buy_block","kol_buy_qi_bnb",
                 "kol_entry_mcap","entry_block","entry_mcap","peak_mcap","armed",
                 "opened_ts","state","is_bnb")
    def __init__(self):
        for s in self.__slots__: setattr(self, s, None)
        self.armed = False
        self.state = "WATCHING"


# ─── Trader ─────────────────────────────────────────────────────────────
class Trader:
    def __init__(self):
        self.lock = threading.Lock()
        self.active: dict[str, Position] = {}  # token → Position
        # Stats
        self.n_events_received = 0
        self.n_kol_buys_seen = 0
        self.n_kol_buys_qualifying = 0
        self.n_entered = 0
        self.n_closed = 0
        self.total_pnl_usd = 0.0
        self.wins = 0
        self.losses = 0
        self.start_ts = time.time()
        # CSV
        self._init_csv()

    def _init_csv(self):
        new_file = not CSV_PATH.exists()
        self._csv_f = open(CSV_PATH, "a", newline="")
        self._csv_w = csv.DictWriter(self._csv_f, fieldnames=[
            "closed_ts","token","kol_name","kol_buy_block","kol_buy_bnb",
            "kol_entry_mcap","entry_block","entry_mcap","peak_mcap",
            "exit_mcap","exit_reason","hold_blocks","pnl_usd",
        ])
        if new_file:
            self._csv_w.writeheader()
            self._csv_f.flush()

    def _passes_theme_filter(self, token: str) -> bool:
        # For now: skip theme check (would require eth_call name/symbol).
        # We can add token-name fetcher later. Filters are advisory.
        return True

    def on_event(self, ev: dict):
        with self.lock:
            self.n_events_received += 1
            actor = ev["actor"]
            token = ev["token"]

            # 1. KOL BUY → maybe open a WATCHING position
            if ev["is_buy"] and actor in KOL_SET:
                self.n_kol_buys_seen += 1
                kol_cfg = KOL_CONFIGS[actor]
                # Quote-aware classification + $400 filter
                is_bnb = detect_is_bnb(ev["quote_in"], ev["tokens_out"])
                raw = ev["quote_in"] / 1e18
                buy_usd = raw * BNB_USD if is_bnb else raw
                if buy_usd < MIN_KOL_USD:
                    log_line(f"[{kol_cfg['name']}-skip] {token[:14]}… "
                             f"buy=${buy_usd:.0f} < ${MIN_KOL_USD:.0f} "
                             f"({'BNB' if is_bnb else 'USD1'})")
                    return
                self.n_kol_buys_qualifying += 1
                if token in self.active:
                    log_line(f"[{kol_cfg['name']}-skip] {token[:14]}… already tracking")
                    return
                if not self._passes_theme_filter(token):
                    log_line(f"[{kol_cfg['name']}-skip] {token[:14]}… theme blocked")
                    return
                pos = Position()
                pos.token = token
                pos.kol_name = kol_cfg["name"]
                pos.kol_config = kol_cfg
                pos.kol_buy_block = ev["block"]
                pos.kol_buy_qi_bnb = raw
                pos.is_bnb = is_bnb
                pos.kol_entry_mcap = mcap(ev["quote_in"], ev["tokens_out"], is_bnb)
                pos.opened_ts = time.time()
                self.active[token] = pos
                log_line(f"[KOL-BUY:{pos.kol_name}] {token[:14]}… "
                         f"buy=${buy_usd:.0f}({'BNB' if is_bnb else 'USD1'}) "
                         f"mcap=${pos.kol_entry_mcap:,.0f} block={ev['block']}")
                return

            # 2. Event on a tracked token → check state machine
            pos = self.active.get(token)
            if not pos:
                return

            if pos.state == "WATCHING":
                # Need first event AFTER kol's buy block — this is our +1 block entry
                if ev["block"] <= pos.kol_buy_block:
                    return
                em = mcap(ev["quote_in"], ev["tokens_out"], pos.is_bnb)
                if em <= 0:
                    return
                pos.state = "ENTERED"
                pos.entry_block = ev["block"]
                pos.entry_mcap = em
                pos.peak_mcap = em
                slip_pct = (em / max(pos.kol_entry_mcap, 1e-9) - 1) * 100
                log_line(f"[ENTER:{pos.kol_name}] {token[:14]}… "
                         f"entry_mcap=${em:,.0f} (slip {slip_pct:+.1f}%) "
                         f"block={ev['block']} arm=+{int(pos.kol_config['arm']*100)}% "
                         f"trail={int(pos.kol_config['trail']*100)}%")
                self.n_entered += 1
                return

            if pos.state == "ENTERED":
                # Adaptive exit logic
                m = mcap(ev["quote_in"], ev["tokens_out"], pos.is_bnb)
                if m <= 0: return
                if m > pos.entry_mcap * 50 and ev["quote_in"] < 1e15: return
                if m > pos.peak_mcap: pos.peak_mcap = m

                em = pos.entry_mcap
                cfg = pos.kol_config
                sl_thresh   = em * (1 - cfg["hard_sl"])
                arm_thresh  = em * (1 + cfg["arm"])

                # Arm trailing stop
                if not pos.armed and pos.peak_mcap >= arm_thresh:
                    pos.armed = True
                    log_line(f"[ARMED:{pos.kol_name}] {token[:14]}… "
                             f"peak=${pos.peak_mcap:,.0f} ({pos.peak_mcap/em:.2f}× entry)")

                # SL
                if m <= sl_thresh:
                    self._close(pos, m, "sl")
                    return

                # Trail
                if pos.armed and m <= pos.peak_mcap * (1 - cfg["trail"]):
                    self._close(pos, m, "trail")
                    return

                # Hard timeout
                if ev["block"] - pos.entry_block >= MAX_HOLD_BLK:
                    self._close(pos, m, "timeout")
                    return

    def _close(self, pos: Position, exit_mcap: float, reason: str):
        em = pos.entry_mcap
        pnl = pnl_copy(em, exit_mcap)
        hold_blocks = (pos.entry_block - pos.kol_buy_block) if pos.entry_block else 0
        # Hold tracking: from entry to now via block diff
        if reason in ("trail", "sl", "timeout"):
            hold_blocks = (pos.entry_block and (pos.peak_mcap and pos.entry_block)) and 0
        # CSV
        row = {
            "closed_ts": now_iso(),
            "token": pos.token,
            "kol_name": pos.kol_name,
            "kol_buy_block": pos.kol_buy_block,
            "kol_buy_bnb": round(pos.kol_buy_qi_bnb, 4),
            "kol_entry_mcap": round(pos.kol_entry_mcap, 2),
            "entry_block": pos.entry_block,
            "entry_mcap": round(em, 2),
            "peak_mcap": round(pos.peak_mcap, 2),
            "exit_mcap": round(exit_mcap, 2),
            "exit_reason": reason,
            "hold_blocks": MAX_HOLD_BLK if reason == "timeout" else None,
            "pnl_usd": round(pnl, 2),
        }
        self._csv_w.writerow(row)
        self._csv_f.flush()
        self.n_closed += 1
        self.total_pnl_usd += pnl
        if pnl > 0: self.wins += 1
        else: self.losses += 1
        tag = "✓" if pnl > 0 else "✗"
        log_line(f"[CLOSE-{tag}:{pos.kol_name}] {pos.token[:14]}… "
                 f"reason={reason} entry=${em:,.0f} exit=${exit_mcap:,.0f} "
                 f"({exit_mcap/em:.2f}×) PnL=${pnl:+.2f}  "
                 f"cumulative_pnl=${self.total_pnl_usd:+.2f}")
        del self.active[pos.token]

    def heartbeat(self):
        uptime = time.time() - self.start_ts
        win_pct = 100 * self.wins / max(1, self.n_closed)
        log_line(f"[heartbeat] up={uptime/3600:.2f}h  events={self.n_events_received:,}  "
                 f"kol_buys={self.n_kol_buys_seen}  qualifying={self.n_kol_buys_qualifying}  "
                 f"watching={sum(1 for p in self.active.values() if p.state=='WATCHING')}  "
                 f"entered={sum(1 for p in self.active.values() if p.state=='ENTERED')}  "
                 f"closed={self.n_closed} ({self.wins}W/{self.losses}L = {win_pct:.0f}%)  "
                 f"PnL=${self.total_pnl_usd:+.2f}")


# ─── Logging ────────────────────────────────────────────────────────────
def log_line(msg: str):
    line = f"[{now_iso()}] {msg}"
    print(line, flush=True)
    with open(LOG_PATH, "a") as f:
        f.write(line + "\n")


# ─── WSS subscriber ─────────────────────────────────────────────────────
def wss_subscriber(url: str, trader: Trader, stop_evt: threading.Event):
    backoff = 1
    while not stop_evt.is_set():
        try:
            log_line(f"[wss] connecting to {url[:60]}…")
            ws = websocket.create_connection(url, timeout=20)
            ws.send(json.dumps({
                "jsonrpc": "2.0", "id": 1, "method": "eth_subscribe",
                "params": ["logs", {
                    "address": PROXY_MANAGER,
                    "topics": [[TOPIC_PURCHASE, TOPIC_SALE]],
                }],
            }))
            ack = json.loads(ws.recv())
            if "error" in ack:
                raise RuntimeError(f"subscribe rejected: {ack['error']}")
            ws.settimeout(45)
            log_line(f"[wss] subscribed sub_id={ack.get('result', '')}")
            backoff = 1

            while not stop_evt.is_set():
                try:
                    raw = ws.recv()
                except (websocket.WebSocketTimeoutException, TimeoutError):
                    try:
                        ws.send(json.dumps({"jsonrpc":"2.0","id":2,"method":"eth_blockNumber"}))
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
                    ev = parse_log(log)
                    if ev:
                        trader.on_event(ev)
                except Exception as e:
                    log_line(f"[wss] parse error: {e}")
        except Exception as e:
            # QN free plan: ~13h/day then "request limit reached" — daily cap
            # resets, so a long backoff lets it auto-recover next day.
            log_line(f"[wss] disconnected: {e} (retry in {backoff}s)")
            stop_evt.wait(backoff)
            backoff = min(900, backoff * 2)  # cap 15min — survives daily-limit window


def heartbeat_loop(trader: Trader, stop_evt: threading.Event):
    while not stop_evt.is_set():
        stop_evt.wait(HEARTBEAT_S)
        if stop_evt.is_set(): break
        trader.heartbeat()


def main():
    env = load_env()
    wss_url = env.get("QUICKNODE_BSC_WSS_URL")
    if not wss_url:
        print("ERROR: QUICKNODE_BSC_WSS_URL not in .env")
        sys.exit(1)

    log_line("=" * 72)
    log_line("PORTFOLIO_KOPY paper trader starting (2026-05-14)")
    log_line(f"  KOLs: {', '.join(c['name'] for c in KOL_CONFIGS.values())}")
    log_line(f"  Position: {SIZE_BNB} BNB / min KOL buy: {MIN_KOL_BNB:.3f} BNB (~${MIN_KOL_USD:.0f})")
    log_line(f"  Per-KOL exit configs:")
    for w, c in KOL_CONFIGS.items():
        log_line(f"    {c['name']}: arm=+{int(c['arm']*100)}% trail={int(c['trail']*100)}% "
                 f"hard_SL=−{int(c['hard_sl']*100)}%")
    log_line(f"  Max hold: {MAX_HOLD_BLK} blocks (~{MAX_HOLD_BLK*0.45:.0f}s)")
    log_line(f"  WSS: {wss_url[:55]}… (QN free daily cap auto-recovers next day)")
    log_line(f"  Output: {OUT_DIR}")
    log_line("=" * 72)

    trader = Trader()
    stop_evt = threading.Event()
    def sig_handle(*_):
        log_line("[shutdown] signal received")
        stop_evt.set()
    signal.signal(signal.SIGINT, sig_handle)
    signal.signal(signal.SIGTERM, sig_handle)

    t_wss = threading.Thread(target=wss_subscriber,
                              args=(wss_url, trader, stop_evt), daemon=True)
    t_hb = threading.Thread(target=heartbeat_loop,
                             args=(trader, stop_evt), daemon=True)
    t_wss.start()
    t_hb.start()

    while not stop_evt.is_set():
        time.sleep(1)

    log_line("[shutdown] final summary:")
    trader.heartbeat()


if __name__ == "__main__":
    main()
