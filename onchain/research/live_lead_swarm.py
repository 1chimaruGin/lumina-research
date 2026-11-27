#!/usr/bin/env python3
"""
live_lead_swarm.py — LEAD_WALLET_SWARM live paper trader (2026-05-16).

Strategy (iron-law validated, see feedback_iron_law_enter_early):
  Copy the 55 "edge-survivor" lead wallets — wallets that are first-movers
  (avg_entry_offset ≤ 3) with proven PnL AND whose edge SURVIVES being
  copied at +1 block (the 5.9% of 967 candidates that passed track8).

  Entry: first event AFTER a swarm wallet's ≥$400 BUY (+1 block).
  Exit:  single validated adaptive trail — arm=+20%, trail=10%, hard_SL=−30%,
         max_hold=200 blk. (Same config used in the track8 validation, so
         live results are directly comparable to the $184/day backtest.)

  Position 0.03 BNB paper. Costs: 1% fee/side + size-aware slip + 1 gwei gas.

Survivor list is read from the track8 CSV at startup, is_survivor==1, minus
a hard blocklist of contract/router addresses (vanity-mined — not real
wallets, their apparent edge is an aggregation artifact).

Runs ALONGSIDE live_portfolio_kopy.py (separate output dir, separate WSS sub).

Output:
  research/2026-05-16_lead_swarm_live/{log.txt,trades.csv,stdout.log}
"""
import json, os, sys, time, threading, signal, csv
from pathlib import Path
from collections import defaultdict
from datetime import datetime, timezone

import websocket

PROXY_MANAGER  = "0x5c952063c7fc8610ffdb798152d69f0b9550762b"
TOPIC_PURCHASE = "0x7db52723a3b2cdd6164364b3b766e65e540d7be48ffa89582956d8eaebe62942"
TOPIC_SALE     = "0x0a5575b3648bae2210cee56bf33254cc1ddfbc7bf637c0af2ac18b14fb1bae19"

SURVIVOR_CSV = Path("/home/kyi/LuminaV2/onchain/research/2026-05-16_lead_swarm_usd1fix.csv")
# Contract / vanity-mined router addresses — NOT copyable wallets. Hard-exclude.
BLOCKLIST = {
    "0x0000000066a11ebb120b2a3b473ee97795651823",  # gas-mined prefix → router
    "0x324def3d568d6a9997e5385fc8e66c9755555555",  # vanity suffix → bot contract
}

# Single validated adaptive config (matches track8 backtest exactly)
ARM_PCT = 0.20
TRAIL_PCT = 0.10
HARD_SL_PCT = 0.30
MAX_HOLD_BLK = 200

SIZE_BNB = 0.03
FEE_PER_SIDE = 0.01
GAS_BNB = 0.00056
BNB_USD = 640.0
TOTAL_SUPPLY = 1_000_000_000
MIN_BUY_USD = 400.0
MIN_BUY_BNB = MIN_BUY_USD / BNB_USD
HEARTBEAT_S = 60

OUT_DIR  = Path("/home/kyi/LuminaV2/onchain/research/2026-05-16_lead_swarm_usd1fix_live")
OUT_DIR.mkdir(parents=True, exist_ok=True)
CSV_PATH = OUT_DIR / "trades.csv"
LOG_PATH = OUT_DIR / "log.txt"


def load_env():
    env = {}
    p = Path("/home/kyi/LuminaV2/onchain/launchpad-snipe/.env")
    for line in p.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip()
    return env


def load_survivors():
    swarm = {}
    with open(SURVIVOR_CSV) as f:
        r = csv.DictReader(f)
        for row in r:
            if row.get("is_survivor") != "1":
                continue
            w = row["wallet"].lower()
            if w in BLOCKLIST:
                continue
            swarm[w] = {
                "bt_trades": int(row["copy_trades"]),
                "bt_win": float(row["copy_win_pct"]),
                "bt_per_trade": float(row["copy_per_trade_usd"]),
            }
    return swarm


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def mcap(qi, to, is_bnb=True):
    """Quote-aware mcap. BNB pair → ×BNB_USD; USD1 pair → already USD (×1)."""
    if not to or to == 0: return 0
    q = (float(qi) / float(to)) * TOTAL_SUPPLY
    return q * BNB_USD if is_bnb else q


def detect_is_bnb(qi, to):
    """Live USD1 classifier (99.8% acc, same heuristic as _token_quote):
    BNB-formula mcap ≥ $500k ⇒ token is USD1-quoted."""
    if not to or to == 0:
        return True
    return (float(qi) / float(to)) * TOTAL_SUPPLY * BNB_USD < 500_000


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


class Position:
    __slots__ = ("token","wallet","kol_buy_block","kol_buy_bnb","kol_entry_mcap",
                 "entry_block","entry_mcap","peak_mcap","armed","state","opened_ts",
                 "is_bnb")
    def __init__(self):
        for s in self.__slots__: setattr(self, s, None)
        self.armed = False
        self.state = "WATCHING"


class Trader:
    def __init__(self, swarm):
        self.swarm = swarm
        self.lock = threading.Lock()
        self.active = {}
        self.n_events = 0
        self.n_swarm_buys = 0
        self.n_qualifying = 0
        self.n_entered = 0
        self.n_closed = 0
        self.total_pnl = 0.0
        self.wins = 0
        self.losses = 0
        self.per_wallet = defaultdict(lambda: {"n": 0, "pnl": 0.0})
        self.start_ts = time.time()
        new = not CSV_PATH.exists()
        self._f = open(CSV_PATH, "a", newline="")
        self._w = csv.DictWriter(self._f, fieldnames=[
            "closed_ts","token","wallet","kol_buy_block","kol_buy_bnb",
            "entry_block","entry_mcap","peak_mcap","exit_mcap",
            "exit_reason","pnl_usd"])
        if new:
            self._w.writeheader(); self._f.flush()

    def on_event(self, ev):
        with self.lock:
            self.n_events += 1
            actor, token = ev["actor"], ev["token"]

            if ev["is_buy"] and actor in self.swarm:
                self.n_swarm_buys += 1
                is_bnb = detect_is_bnb(ev["quote_in"], ev["tokens_out"])
                raw = ev["quote_in"] / 1e18
                buy_usd = raw * BNB_USD if is_bnb else raw
                if buy_usd < MIN_BUY_USD:
                    return
                self.n_qualifying += 1
                if token in self.active:
                    return
                pos = Position()
                pos.token = token
                pos.wallet = actor
                pos.kol_buy_block = ev["block"]
                pos.kol_buy_bnb = raw
                pos.is_bnb = is_bnb
                pos.kol_entry_mcap = mcap(ev["quote_in"], ev["tokens_out"], is_bnb)
                pos.opened_ts = time.time()
                self.active[token] = pos
                log_line(f"[SWARM-BUY] {actor[:12]}… {token[:12]}… "
                         f"buy=${buy_usd:.0f}({'BNB' if is_bnb else 'USD1'}) "
                         f"mcap=${pos.kol_entry_mcap:,.0f} blk={ev['block']}")
                return

            pos = self.active.get(token)
            if not pos:
                return

            if pos.state == "WATCHING":
                if ev["block"] <= pos.kol_buy_block:
                    return
                em = mcap(ev["quote_in"], ev["tokens_out"], pos.is_bnb)
                if em <= 0:
                    return
                pos.state = "ENTERED"
                pos.entry_block = ev["block"]
                pos.entry_mcap = em
                pos.peak_mcap = em
                self.n_entered += 1
                slp = (em / max(pos.kol_entry_mcap, 1e-9) - 1) * 100
                log_line(f"[ENTER] {pos.wallet[:12]}… {token[:12]}… "
                         f"entry=${em:,.0f} (slip {slp:+.1f}%) blk={ev['block']}")
                return

            if pos.state == "ENTERED":
                m = mcap(ev["quote_in"], ev["tokens_out"], pos.is_bnb)
                if m <= 0: return
                if m > pos.entry_mcap * 50 and ev["quote_in"] < 1e15: return
                if m > pos.peak_mcap: pos.peak_mcap = m
                em = pos.entry_mcap
                sl_thresh = em * (1 - HARD_SL_PCT)
                arm_thresh = em * (1 + ARM_PCT)
                if not pos.armed and pos.peak_mcap >= arm_thresh:
                    pos.armed = True
                    log_line(f"[ARMED] {token[:12]}… peak=${pos.peak_mcap:,.0f} "
                             f"({pos.peak_mcap/em:.2f}×)")
                if m <= sl_thresh:
                    self._close(pos, m, "sl"); return
                if pos.armed and m <= pos.peak_mcap * (1 - TRAIL_PCT):
                    self._close(pos, m, "trail"); return
                if ev["block"] - pos.entry_block >= MAX_HOLD_BLK:
                    self._close(pos, m, "timeout"); return

    def _close(self, pos, exit_mcap, reason):
        pnl = pnl_copy(pos.entry_mcap, exit_mcap)
        self._w.writerow({
            "closed_ts": now_iso(), "token": pos.token, "wallet": pos.wallet,
            "kol_buy_block": pos.kol_buy_block,
            "kol_buy_bnb": round(pos.kol_buy_bnb, 4),
            "entry_block": pos.entry_block,
            "entry_mcap": round(pos.entry_mcap, 2),
            "peak_mcap": round(pos.peak_mcap, 2),
            "exit_mcap": round(exit_mcap, 2),
            "exit_reason": reason, "pnl_usd": round(pnl, 2)})
        self._f.flush()
        self.n_closed += 1
        self.total_pnl += pnl
        if pnl > 0: self.wins += 1
        else: self.losses += 1
        pw = self.per_wallet[pos.wallet]
        pw["n"] += 1; pw["pnl"] += pnl
        tag = "✓" if pnl > 0 else "✗"
        log_line(f"[CLOSE-{tag}] {pos.wallet[:12]}… {pos.token[:12]}… "
                 f"{reason} entry=${pos.entry_mcap:,.0f} exit=${exit_mcap:,.0f} "
                 f"({exit_mcap/pos.entry_mcap:.2f}×) pnl=${pnl:+.2f} "
                 f"cum=${self.total_pnl:+.2f}")
        del self.active[pos.token]

    def heartbeat(self):
        up = time.time() - self.start_ts
        wp = 100 * self.wins / max(1, self.n_closed)
        log_line(f"[heartbeat] up={up/3600:.2f}h events={self.n_events:,} "
                 f"swarm_buys={self.n_swarm_buys} qual={self.n_qualifying} "
                 f"watching={sum(1 for p in self.active.values() if p.state=='WATCHING')} "
                 f"entered={sum(1 for p in self.active.values() if p.state=='ENTERED')} "
                 f"closed={self.n_closed} ({self.wins}W/{self.losses}L={wp:.0f}%) "
                 f"PnL=${self.total_pnl:+.2f}")


def log_line(msg):
    line = f"[{now_iso()}] {msg}"
    print(line, flush=True)
    with open(LOG_PATH, "a") as f:
        f.write(line + "\n")


def wss_subscriber(url, trader, stop_evt):
    backoff = 1
    while not stop_evt.is_set():
        try:
            log_line(f"[wss] connecting {url[:55]}…")
            ws = websocket.create_connection(url, timeout=20)
            ws.send(json.dumps({"jsonrpc":"2.0","id":1,"method":"eth_subscribe",
                "params":["logs",{"address":PROXY_MANAGER,
                                   "topics":[[TOPIC_PURCHASE,TOPIC_SALE]]}]}))
            ack = json.loads(ws.recv())
            if "error" in ack:
                raise RuntimeError(f"subscribe rejected: {ack['error']}")
            ws.settimeout(45)
            log_line(f"[wss] subscribed sub_id={ack.get('result','')}")
            backoff = 1
            while not stop_evt.is_set():
                try:
                    raw = ws.recv()
                except (websocket.WebSocketTimeoutException, TimeoutError):
                    try:
                        ws.send(json.dumps({"jsonrpc":"2.0","id":2,
                                            "method":"eth_blockNumber"}))
                        ws.recv(); continue
                    except Exception:
                        break
                if not raw: continue
                try:
                    msg = json.loads(raw)
                    if msg.get("method") != "eth_subscription":
                        continue
                    ev = parse_log(msg["params"]["result"])
                    if ev:
                        trader.on_event(ev)
                except Exception as e:
                    log_line(f"[wss] parse error: {e}")
        except Exception as e:
            log_line(f"[wss] disconnected: {e} (retry {backoff}s)")
            stop_evt.wait(backoff)
            backoff = min(900, backoff * 2)   # QN free daily cap → long backoff


def heartbeat_loop(trader, stop_evt):
    while not stop_evt.is_set():
        stop_evt.wait(HEARTBEAT_S)
        if stop_evt.is_set(): break
        trader.heartbeat()


def main():
    env = load_env()
    wss_url = env.get("QUICKNODE_BSC_WSS_URL")
    if not wss_url:
        print("ERROR: QUICKNODE_BSC_WSS_URL missing"); sys.exit(1)

    swarm = load_survivors()
    log_line("=" * 72)
    log_line("LEAD_WALLET_SWARM live paper trader (2026-05-16)")
    log_line(f"  Swarm: {len(swarm)} edge-survivor wallets "
             f"(25 USD1-corrected survivors − blocklisted router/contract addrs)")
    log_line(f"  Config: copy ≥${MIN_BUY_USD:.0f} buy at +1 block; "
             f"arm=+{int(ARM_PCT*100)}% trail={int(TRAIL_PCT*100)}% "
             f"hard_SL=−{int(HARD_SL_PCT*100)}% max={MAX_HOLD_BLK}blk")
    log_line(f"  Position: {SIZE_BNB} BNB paper")
    log_line(f"  Backtest reference: 55-wallet swarm ≈ $170-184/day @0.03 BNB "
             f"(in-sample; live haircut expected)")
    log_line(f"  WSS: {wss_url[:50]}… (QN free daily cap auto-recovers)")
    log_line(f"  Output: {OUT_DIR}")
    log_line("=" * 72)

    trader = Trader(swarm)
    stop_evt = threading.Event()
    def sig(*_):
        log_line("[shutdown] signal"); stop_evt.set()
    signal.signal(signal.SIGINT, sig)
    signal.signal(signal.SIGTERM, sig)

    threading.Thread(target=wss_subscriber, args=(wss_url, trader, stop_evt),
                     daemon=True).start()
    threading.Thread(target=heartbeat_loop, args=(trader, stop_evt),
                     daemon=True).start()
    while not stop_evt.is_set():
        time.sleep(1)
    log_line("[shutdown] final:")
    trader.heartbeat()


if __name__ == "__main__":
    main()
