#!/usr/bin/env python3
"""
live_paper_trade.py — 24/7 paper trading simulator for four.meme snipes.

Polls the chain every POLL_INTERVAL seconds (default 10s, no mempool). For each
new token:
  1. Read dev_score from watchlist JSON. Enter (paper) if score >= MIN_DEV_SCORE.
  2. Track events, apply progressive exit rules (TP, SL, dead_buyers, no_kol, terminal).
  3. Log every closed position to live_paper_trades.csv with realistic PnL.

RPC usage: ~3 eth_getLogs calls per 10s tick = ~1800/hour = very efficient.
  Chainlink BNB/USD cached per 500 blocks (~6min).

Usage:
  python3 tools/live_paper_trade.py \
      --watchlist /home/kyi/LuminaV2/onchain/watchlist_LIVE_W12-W16.json \
      --output /home/kyi/LuminaV2/onchain/live_paper_trades.csv
"""
import argparse
import csv
import json
import os
import signal
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Optional

JST = timezone(timedelta(hours=9))

def _jst() -> str:
    return datetime.now(JST).strftime("%H:%M:%S JST")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mcap_lib import (
    RPC, PROXY_MANAGER, TOPIC_PURCHASE, TOPIC_SALE,
    parse_trade, mcap_usd_from_trade, INITIAL_RESERVE, TOTAL_SUPPLY,
    TOKEN_MANAGER_HELPER3, SELECTOR_GET_TOKEN_INFO,
)

# ── Strategy parameters (validated on UNBIASED Apr 7-19 on-chain walk-forward) ──
# The biased walk-forward (Dune-filtered pool) suggested 0.50, but unbiased
# real-world data (all 143 devs) needs 0.80 to cut through noise.
MIN_DEV_SCORE   = 0.80
TAKE_PROFIT_X   = 5.0
STOP_LOSS_PCT   = 20.0
MIN_BUYERS_5S   = 2
MIN_BUYERS_15S  = 5
NO_KOL_EXIT_T   = 15
TERMINAL_T      = 60

# ── Cost model (matches strategy_sim_v2) ───────────────────────────────────
SIZE_BNB        = 0.03
FEE_PER_SIDE    = 0.01
SLIP_PER_SIDE   = 0.01
GAS_BNB         = 0.001

# ── KOL-weighted exit dynamics ──────────────────────────────────────────────
STRONG_KOL_WEIGHT = 1.30   # fallback for pre-#4 logic (kept as safety cap)
WEAK_KOL_WEIGHT   = 0.90

# ── IMPROVEMENT #4: Per-KOL exit specialization (VALIDATED, +7.6%) ──────────
# Linear scaling: TP = base(5x) × kol_weight. Terminal = base(60s) × kol_weight.
# (Earlier tried ² scaling — too aggressive, reduced PnL. Linear is the sweet spot.)
PER_KOL_TP_MIN   = 2.0
PER_KOL_TP_MAX   = 15.0
PER_KOL_TERM_MIN = 30
PER_KOL_TERM_MAX = 180

# ── IMPROVEMENT #2: Pair-score filter (DISABLED — hurt PnL -23% in ablation) ─
# Keep code path but set thresholds so nothing fires. Only trusted-boost remains
# (>=3.0 → 12x TP) since that's strictly additive. The weak-exit is what hurt.
PAIR_TRUSTED_SMOOTHED = 3.0     # still used for positive boost
PAIR_WEAK_SMOOTHED    = 0.0     # disabled (nothing below this)
PAIR_ENABLE_WEAK_EXIT = False   # the harmful part — never trigger

# ── IMPROVEMENT #3: Time-of-day filter (JST) — OPTIONAL ─────────────────────
# +7% alone but doesn't stack with #4. Kept disabled by default; enable via env.
# Mild parameters validated: HOT 0.85, COLD 1.15 (aggressive 0.60/1.25 broke it)
HOT_HOURS_JST     = {4, 5, 6, 7, 8, 9, 10}
COLD_HOURS_JST    = {0, 1, 2, 3, 23}
HOT_HOURS_MULT    = 0.85
COLD_HOURS_MULT   = 1.15
ENABLE_TOD_FILTER = False   # set True only if running WITHOUT #4

# ── ANTI-MANIPULATION SIGNALS ───────────────────────────────────────────────
# #1 Bundle detection — DISABLED. Validated on 50-day walk-forward (2026-03-01→04-19)
# at threshold 3 it turned +$1230 baseline into -$802 (−$2000 swing). Root cause:
# the 3+ "non-dev, non-KOL" buyers in the creation window are mostly competing
# auto-snipers / MEV bots, not wash bundles — filtering them out kills the hottest
# tokens. Keeping code behind an ENABLED flag so a tighter threshold could be
# re-tested later, but it's off by default.
BUNDLE_ENABLED         = False
BUNDLE_WINDOW_BLOCKS   = 1
BUNDLE_MAX_NON_DEV     = 3

# #3 Sell-ratio exit — catches early distribution before mcap collapses.
# If sells are >=40% of all events between 10-30s after creation, we're seeing
# the dev/bundle exit. Bail at current mcap rather than waiting for mcap to drop.
SELL_RATIO_T_MIN       = 10    # need this many seconds of history before signal is meaningful
SELL_RATIO_T_MAX       = 30    # stop applying beyond this (other exits handle late phase)
SELL_RATIO_MIN_EVENTS  = 5     # need at least this many total events to compute a ratio
SELL_RATIO_THRESHOLD   = 0.40  # sells/(buys+sells) >= this → exit

# ── Real-time dev blacklist ─────────────────────────────────────────────────
BLACKLIST_MIN_TRADES   = 15
BLACKLIST_MAX_WIN_RATE = 0.20
BLACKLIST_MAX_AVG_PNL  = -0.0005

# ── Execution loop ─────────────────────────────────────────────────────────
POLL_INTERVAL_S = 10       # tick every 10s (vs 0.75s block time)
BSC_BLOCK_TIME = 0.45
LOG_FLUSH_EVERY = 5        # flush CSV every N closes

# ── KOL wallet → name (from run_weekly_pipeline.py) ────────────────────────
KOL_WALLETS = {
    "0xbf004bff64725914ee36d03b87d6965b0ced4903": "A",
    "0xfe631cd3c9f7e879f936515265302677805f87b9": "B",
    "0x7a2363a401b2340c7941dd2eeff0196a5078d2e6": "C",
    "0x2ce9d43d1cba6ae31d7f07bfe0098dfa2d833373": "D",
    "0x085111103c78e708199e1779789eefe9529d5d3a": "E",
    "0x176e6378b7c9010f0456bee76ce3039d36dc37c8": "F",
    "0x7e8fb0392542812476d9f2d0d71c01d1fa0776c5": "G",
    "0xa7d4ffc4eca3c71af150ce302560a9d04a1d2b9f": "H",
    "0x077b9981bc8a2ca417cea41861111da63266988b": "I",
    "0x8d5624fa29526c879a1ca7560961e4c5a08089ae": "J",
    "0xa05ec35f7d1eba823cff2ed26aeaed419683742f": "K",
    "0x0cfba30f815e6209bb60480236dad04e00e5c7c9": "L",
    "0xc2c6acd377458010713e733e1b21dd6f670d091c": "M",
    "0x76a280376c5332abbbae1786a73c70116906e757": "N",
    "0x38e47fece3ea323e864c65410f6458c820eaa897": "O",
}


def load_env():
    for candidate in ["/home/kyi/LuminaV2/onchain/launchpad-snipe/.env",
                      "launchpad-snipe/.env", ".env", "../launchpad-snipe/.env"]:
        if os.path.exists(candidate):
            env = {}
            with open(candidate) as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    env[k.strip()] = v.strip()
            return env
    return {}


# ── Position state ─────────────────────────────────────────────────────────

class Position:
    __slots__ = ("token", "dev", "dev_name", "dev_score",
                 "create_block", "entry_block", "entry_time_s",
                 "entry_mcap_usd", "is_bnb_quote", "bnb_px_at_create",
                 "max_funds", "V_quote_wei",
                 "events", "non_dev_buyers",
                 "kol_arrived_at_s", "kol_name",
                 "peak_mcap_seen", "low_mcap_seen")

    def __init__(self):
        for slot in self.__slots__:
            setattr(self, slot, None)
        self.events = []
        self.non_dev_buyers = set()
        self.peak_mcap_seen = 0.0
        self.low_mcap_seen = float("inf")


# ── Live tracker ───────────────────────────────────────────────────────────

class LiveTracker:
    def __init__(self, watchlist_path: str, rpc: RPC, output_csv: str,
                 heartbeat_interval: int = 60):
        with open(watchlist_path) as f:
            self.watchlist = json.load(f)
        self.dev_scores  = self.watchlist.get("dev_scores", {})
        self.kol_weights = self.watchlist.get("kol_weights", {})
        # IMPROVEMENT #2: load pair scores; keys are "dev|KOL"
        self.pair_scores = self.watchlist.get("pair_scores", {})
        print(f"Watchlist: {len(self.dev_scores)} devs, {len(self.kol_weights)} KOL weights, "
              f"{len(self.pair_scores)} pairs")
        print(f"Trained on: {self.watchlist.get('trained_on')}")

        self.rpc = rpc
        self.output_csv = output_csv
        self.heartbeat = heartbeat_interval

        self.seen_tokens  = set()
        self.active: dict[str, Position] = {}
        self.closed_count = 0
        self.last_scanned_block: Optional[int] = None
        self.bnb_price_current: Optional[float] = None
        self.bnb_price_last_refresh = 0.0
        # Real-time dev blacklist (IMPROVEMENT 2)
        self.dev_stats: dict[str, dict] = defaultdict(lambda: {"n": 0, "wins": 0, "pnl_bnb": 0.0})
        self.blacklist: set = set()
        self._load_dev_stats_from_csv()
        self._init_output_csv()

        # Token info cache for migration / quote detection
        self._token_info_cache: dict[str, dict] = {}

        # Shutdown flag
        self._stop = False
        signal.signal(signal.SIGINT,  self._sigterm)
        signal.signal(signal.SIGTERM, self._sigterm)

    def _sigterm(self, *_):
        print("\n[shutdown] closing open positions at current mcap...")
        self._stop = True

    def _load_dev_stats_from_csv(self):
        """
        Replay existing live_paper_trades.csv to rebuild per-dev stats for blacklist.
        Called once at startup.
        """
        if not os.path.exists(self.output_csv):
            return
        try:
            with open(self.output_csv) as f:
                for r in csv.DictReader(f):
                    dev_name = r.get("dev_name", "")
                    try:
                        pnl = float(r.get("pnl_bnb", 0))
                    except ValueError:
                        continue
                    s = self.dev_stats[dev_name]
                    s["n"] += 1
                    s["pnl_bnb"] += pnl
                    if pnl > 0:
                        s["wins"] += 1
        except Exception as e:
            print(f"[warn] _load_dev_stats_from_csv: {e}")
        # Compute initial blacklist
        self._update_blacklist()
        if self.blacklist:
            print(f"[blacklist] {len(self.blacklist)} devs blacklisted from history: "
                  f"{sorted(self.blacklist)}")

    def _update_blacklist(self):
        """Recompute blacklist based on current dev_stats."""
        new_bl = set()
        for dev, s in self.dev_stats.items():
            if s["n"] < BLACKLIST_MIN_TRADES:
                continue
            win_rate = s["wins"] / s["n"]
            avg_pnl = s["pnl_bnb"] / s["n"]
            if win_rate < BLACKLIST_MAX_WIN_RATE or avg_pnl < BLACKLIST_MAX_AVG_PNL:
                new_bl.add(dev)
        # Log changes
        added   = new_bl - self.blacklist
        removed = self.blacklist - new_bl
        if added:
            for d in added:
                s = self.dev_stats[d]
                print(f"[{_jst()} BLACKLIST+] {d} "
                      f"n={s['n']} win={100*s['wins']/s['n']:.0f}% "
                      f"avg={1000*s['pnl_bnb']/s['n']:+.2f}mBNB")
        if removed:
            for d in removed:
                print(f"[{_jst()} BLACKLIST-] {d} recovered")
        self.blacklist = new_bl

    def _init_output_csv(self):
        # header fields
        fields = [
            "closed_at_ts", "token", "dev_wallet", "dev_name", "dev_score",
            "create_block", "entry_block", "hold_seconds",
            "entry_mcap_usd", "exit_mcap_usd", "peak_mcap_seen", "low_mcap_seen",
            "exit_reason", "kol_name", "secs_to_kol",
            "n_non_dev_buyers", "is_bnb_quote", "migrated_guess",
            "gross_pct", "net_pnl_pct", "pnl_bnb", "pnl_usd",
        ]
        newfile = not os.path.exists(self.output_csv)
        self._csv_f = open(self.output_csv, "a", newline="")
        self._csv_w = csv.DictWriter(self._csv_f, fieldnames=fields, extrasaction="ignore")
        if newfile:
            self._csv_w.writeheader()
            self._csv_f.flush()

    def _refresh_bnb_price(self, force=False):
        now = time.time()
        if not force and self.bnb_price_current and (now - self.bnb_price_last_refresh) < 120:
            return
        p = self.rpc.bnb_price_usd("latest")
        if p:
            self.bnb_price_current = p
            self.bnb_price_last_refresh = now

    def _dev_name(self, wallet: str) -> str:
        # Matches Dune convention: first 4 chars of address after 0x
        return wallet.lower().removeprefix("0x")[:4]

    def _compute_dev_score(self, wallet: str) -> float:
        name = self._dev_name(wallet)
        entry = self.dev_scores.get(name, {})
        return float(entry.get("score", 0.0))

    def _effective_min_dev_score(self) -> float:
        """IMPROVEMENT #3: adjust entry threshold by JST hour-of-day.
        DISABLED by default (doesn't stack with #4). Set ENABLE_TOD_FILTER=True to re-enable."""
        if not ENABLE_TOD_FILTER:
            return MIN_DEV_SCORE
        hour_jst = datetime.now(JST).hour
        if hour_jst in HOT_HOURS_JST:
            return MIN_DEV_SCORE * HOT_HOURS_MULT
        if hour_jst in COLD_HOURS_JST:
            return MIN_DEV_SCORE * COLD_HOURS_MULT
        return MIN_DEV_SCORE

    def _pair_smoothed(self, dev_name: str, kol: str) -> Optional[float]:
        """IMPROVEMENT #2: look up (dev, KOL) pair's smoothed score."""
        s = self.pair_scores.get(f"{dev_name}|{kol}")
        return float(s["smoothed"]) if s else None

    def _bundle_buyer_count(self, pos: "Position") -> int:
        """#1 Bundle detection: distinct non-dev, non-KOL buyers in the creation window.
        KOLs are excluded — their early presence is a positive signal, not manipulation."""
        cutoff = pos.create_block + BUNDLE_WINDOW_BLOCKS
        return len({e["actor"] for e in pos.events
                    if e["is_buy"] and e["actor"] != pos.dev
                    and e["actor"] not in KOL_WALLETS
                    and e["block"] <= cutoff})

    def _kol_exit_params(self, kol_name: str) -> tuple[float, int]:
        """
        IMPROVEMENT #4 (VALIDATED, +7.6%): per-KOL TP and terminal time.
        Linear scaling by kol_weight — ² was too aggressive in backtest.
        Returns (take_profit_x, terminal_seconds).
        """
        w = float(self.kol_weights.get(kol_name, 1.0))
        tp = max(PER_KOL_TP_MIN, min(PER_KOL_TP_MAX, TAKE_PROFIT_X * w))
        term = max(PER_KOL_TERM_MIN, min(PER_KOL_TERM_MAX, int(TERMINAL_T * w)))
        return tp, term

    def _token_info_once(self, token: str, block) -> Optional[dict]:
        """Cache getTokenInfo per-token (call once per new token)."""
        if token in self._token_info_cache:
            return self._token_info_cache[token]
        try:
            info = self.rpc.get_token_info(token, block)
        except Exception as e:
            print(f"  [warn] getTokenInfo({token[:10]}) fail: {e}")
            return None
        if len(info) < 12:
            return None
        out = {
            "is_bnb_quote": info[2] == 0,
            "max_funds":    info[10] / 1e18,
        }
        self._token_info_cache[token] = out
        return out

    def _back_compute_V(self, first_buy: dict) -> int:
        """V = Δx × (y0 - Δy) / Δy, using first-buy event."""
        y0 = INITIAL_RESERVE * 10**18
        Δx = first_buy["quote_in"]
        Δy = first_buy["tokens_out"]
        if Δy <= 0:
            return 0
        return Δx * (y0 - Δy) // Δy

    def _mcap_usd_at(self, ev: dict, pos: Position) -> Optional[float]:
        return mcap_usd_from_trade(
            ev["quote_in"], ev["tokens_out"],
            pos.is_bnb_quote, pos.bnb_px_at_create,
        )

    def _process_new_token(self, token: str, token_events: list):
        """Called when we see a token for the first time."""
        self.seen_tokens.add(token)

        first_buy = next((e for e in token_events if e["is_buy"]), None)
        if not first_buy:
            return  # first event was a sale — weird, skip

        dev = first_buy["actor"]
        dev_name = self._dev_name(dev)
        dev_score = self._compute_dev_score(dev)

        # IMPROVEMENT #3: Time-of-day-adjusted threshold
        eff_min = self._effective_min_dev_score()
        if dev_score < eff_min:
            return
        if dev_name in self.blacklist:
            return  # real-time blacklist

        # Entry = first non-dev buy. If none in this batch, defer (token stays unseen no — we
        # already added it; but we want to handle it on next tick). Use a lightweight
        # deferred-entry via "non_dev_buyers empty" and requeue.
        entry_ev = next((e for e in token_events
                         if e["is_buy"] and e["actor"] != dev), None)

        info = self._token_info_once(token, first_buy["block"])
        if not info:
            return
        if not self.bnb_price_current:
            return

        pos = Position()
        pos.token = token
        pos.dev = dev
        pos.dev_name = dev_name
        pos.dev_score = dev_score
        pos.create_block = first_buy["block"]
        pos.is_bnb_quote = info["is_bnb_quote"]
        pos.max_funds = info["max_funds"]
        pos.bnb_px_at_create = self.bnb_price_current  # approx; live, close enough
        pos.V_quote_wei = self._back_compute_V(first_buy)
        pos.events = list(token_events)
        pos.non_dev_buyers = {e["actor"] for e in token_events if e["is_buy"] and e["actor"] != dev}

        if pos.is_bnb_quote and pos.bnb_px_at_create is None:
            return

        if entry_ev:
            # Immediate entry — optional bundle gate (disabled by default)
            if BUNDLE_ENABLED:
                n_bundle = self._bundle_buyer_count(pos)
                if n_bundle >= BUNDLE_MAX_NON_DEV:
                    print(f"[{_jst()} BUNDLE] {token[:10]} dev={dev_name} "
                          f"{n_bundle} non-dev buyers in create window — skip")
                    return
            pos.entry_block = entry_ev["block"]
            pos.entry_time_s = time.time()
            pos.entry_mcap_usd = self._mcap_usd_at(entry_ev, pos)
            if pos.entry_mcap_usd is None or pos.entry_mcap_usd <= 0:
                return
            # Check for KOL in this batch
            self._check_kol_arrival(pos, token_events)
            self.active[token] = pos
            print(f"[{_jst()} ENTER] {token[:10]} dev={dev_name}(score={dev_score:.2f}) "
                  f"entry=${pos.entry_mcap_usd:.0f} "
                  f"kol={pos.kol_name or '—'} "
                  f"buyers={len(pos.non_dev_buyers)}")
        else:
            # Deferred: keep around, wait for first non-dev buy on next tick
            pos.entry_block = None
            self.active[token] = pos
            print(f"[{_jst()} WAIT]  {token[:10]} dev={dev_name}(score={dev_score:.2f}) "
                  f"awaiting non-dev buy")

    def _check_kol_arrival(self, pos: Position, events: list):
        if pos.kol_arrived_at_s is not None:
            return
        for e in events:
            name = KOL_WALLETS.get(e["actor"])
            if name and e["is_buy"]:
                if pos.entry_block is None:
                    return
                pos.kol_arrived_at_s = (e["block"] - pos.create_block) * BSC_BLOCK_TIME
                pos.kol_name = name
                return

    def _update_mcap_extremes(self, pos: Position, new_events: list):
        for e in new_events:
            mu = self._mcap_usd_at(e, pos)
            if mu is None:
                continue
            if mu > pos.peak_mcap_seen:
                pos.peak_mcap_seen = mu
            if mu < pos.low_mcap_seen:
                pos.low_mcap_seen = mu

    def _exit_check(self, pos: Position, current_block: int) -> Optional[tuple]:
        """Return (exit_mcap_usd, reason) if exit triggered, else None."""
        if pos.entry_block is None:
            return None
        elapsed_s = (current_block - pos.create_block) * BSC_BLOCK_TIME

        # Current mcap = last event's mcap, or entry if no events after entry
        cur_mcap = pos.entry_mcap_usd
        for e in reversed(pos.events):
            mu = self._mcap_usd_at(e, pos)
            if mu is not None:
                cur_mcap = mu
                break

        ratio = cur_mcap / pos.entry_mcap_usd

        # KOL signal lookup
        kol_weight = self.kol_weights.get(pos.kol_name or "", 1.0)
        has_kol = pos.kol_arrived_at_s is not None
        has_weak_kol = has_kol and kol_weight <= WEAK_KOL_WEIGHT

        # IMPROVEMENT #4: per-KOL TP/terminal scaled by kol_weight²
        if has_kol:
            effective_tp, effective_terminal = self._kol_exit_params(pos.kol_name)
        else:
            effective_tp = TAKE_PROFIT_X
            effective_terminal = TERMINAL_T

        # IMPROVEMENT #2: pair-score override
        # KEEP only the positive-boost path (trusted → longer hold).
        # SKIP weak-exit — validation showed it hurt PnL by killing real winners.
        if has_kol:
            pair_smoothed = self._pair_smoothed(pos.dev_name, pos.kol_name)
            if pair_smoothed is not None:
                if pair_smoothed >= PAIR_TRUSTED_SMOOTHED:
                    effective_tp = max(effective_tp, 12.0)
                    effective_terminal = max(effective_terminal, 180)
                elif PAIR_ENABLE_WEAK_EXIT and pair_smoothed < PAIR_WEAK_SMOOTHED and ratio > 1.10:
                    return (cur_mcap, f"pair_weak({pos.dev_name}|{pos.kol_name}={pair_smoothed:.2f})")

        # Stop loss — always honored
        if ratio <= 1 - STOP_LOSS_PCT / 100:
            return (cur_mcap, f"SL{STOP_LOSS_PCT}%")

        # Take profit
        if ratio >= effective_tp:
            return (pos.entry_mcap_usd * effective_tp, f"TP{effective_tp:.1f}x")

        # Weak-KOL early take (only if no pair override above)
        if has_weak_kol and ratio > 1.05:
            return (cur_mcap, f"weak_kol_take({pos.kol_name}w={kol_weight:.2f})")

        # #3: Sell-ratio exit — detect distribution phase before peak drops
        if SELL_RATIO_T_MIN <= elapsed_s <= SELL_RATIO_T_MAX:
            n_buys  = sum(1 for e in pos.events if e["is_buy"])
            n_sells = len(pos.events) - n_buys
            total = n_buys + n_sells
            if total >= SELL_RATIO_MIN_EVENTS:
                ratio = n_sells / total
                if ratio >= SELL_RATIO_THRESHOLD:
                    return (cur_mcap, f"sell_ratio({n_sells}/{total}={ratio:.2f})")

        # Dead-token kill
        n_buyers = len(pos.non_dev_buyers)
        if elapsed_s >= 5 and n_buyers < MIN_BUYERS_5S:
            return (cur_mcap, f"dead_buyers<{MIN_BUYERS_5S}@5s")
        if elapsed_s >= 15 and n_buyers < MIN_BUYERS_15S:
            return (cur_mcap, f"dead_buyers<{MIN_BUYERS_15S}@15s")

        # No-KOL exit
        if (elapsed_s >= NO_KOL_EXIT_T and not has_kol):
            return (cur_mcap, f"no_kol@{int(elapsed_s)}s")

        # Terminal
        if elapsed_s >= effective_terminal:
            return (cur_mcap, f"terminal@{int(elapsed_s)}s")

        return None

    def _close(self, pos: Position, exit_mcap_usd: float, reason: str):
        # PnL with realistic costs
        gross_ratio = exit_mcap_usd / pos.entry_mcap_usd
        net_ratio   = gross_ratio * (1 - FEE_PER_SIDE - SLIP_PER_SIDE) ** 2
        pnl_bnb     = SIZE_BNB * net_ratio - SIZE_BNB - GAS_BNB
        pnl_usd     = pnl_bnb * (self.bnb_price_current or 640.0)
        hold_s      = (time.time() - pos.entry_time_s) if pos.entry_time_s else 0

        row = {
            "closed_at_ts":     int(time.time()),
            "token":            pos.token,
            "dev_wallet":       pos.dev,
            "dev_name":         pos.dev_name,
            "dev_score":        round(pos.dev_score, 4),
            "create_block":     pos.create_block,
            "entry_block":      pos.entry_block,
            "hold_seconds":     round(hold_s, 1),
            "entry_mcap_usd":   round(pos.entry_mcap_usd, 2),
            "exit_mcap_usd":    round(exit_mcap_usd, 2),
            "peak_mcap_seen":   round(pos.peak_mcap_seen, 2),
            "low_mcap_seen":    round(pos.low_mcap_seen, 2) if pos.low_mcap_seen != float("inf") else "",
            "exit_reason":      reason,
            "kol_name":         pos.kol_name or "",
            "secs_to_kol":      round(pos.kol_arrived_at_s, 1) if pos.kol_arrived_at_s else "",
            "n_non_dev_buyers": len(pos.non_dev_buyers),
            "is_bnb_quote":     int(bool(pos.is_bnb_quote)),
            "migrated_guess":   "",  # optional — could check later
            "gross_pct":        round((gross_ratio - 1) * 100, 2),
            "net_pnl_pct":      round((pnl_bnb / SIZE_BNB) * 100, 2),
            "pnl_bnb":          round(pnl_bnb, 6),
            "pnl_usd":          round(pnl_usd, 2),
        }
        self._csv_w.writerow(row)
        self.closed_count += 1
        if self.closed_count % LOG_FLUSH_EVERY == 0:
            self._csv_f.flush()

        # Update per-dev stats + check blacklist (IMPROVEMENT 2)
        s = self.dev_stats[pos.dev_name]
        s["n"] += 1
        s["pnl_bnb"] += pnl_bnb
        if pnl_bnb > 0: s["wins"] += 1
        # Recompute blacklist only when we have enough data for this dev
        if s["n"] == BLACKLIST_MIN_TRADES or s["n"] % 5 == 0:
            self._update_blacklist()

        tag = "✓" if pnl_bnb > 0 else "✗"
        print(f"[{_jst()} CLOSE {tag}] {pos.token[:10]} {reason:<25} "
              f"entry=${pos.entry_mcap_usd:.0f} exit=${exit_mcap_usd:.0f} "
              f"pnl=${pnl_usd:+.2f} ({pnl_bnb*1000:+.2f}mBNB)")

    def tick(self):
        self._refresh_bnb_price()
        try:
            current_block = self.rpc.block_number()
        except Exception as e:
            print(f"  [warn] block_number fail: {e}"); return

        if self.last_scanned_block is None:
            self.last_scanned_block = current_block
            return
        if current_block <= self.last_scanned_block:
            return

        # Fetch all Purchase+Sale events in the new block range
        try:
            logs = self.rpc.get_logs(
                PROXY_MANAGER, [[TOPIC_PURCHASE, TOPIC_SALE]],
                self.last_scanned_block + 1, current_block,
                max_chunk=2000,
            )
        except Exception as e:
            print(f"  [warn] get_logs fail: {e}"); return

        events = []
        for lg in logs:
            e = parse_trade(lg)
            if e:
                events.append(e)
        events.sort(key=lambda e: (e["block"], e["log_index"]))

        # Group by token
        by_token: dict[str, list] = defaultdict(list)
        for e in events:
            by_token[e["token"]].append(e)

        # Process new tokens
        for token, tev in by_token.items():
            if token not in self.seen_tokens:
                self._process_new_token(token, tev)
            elif token in self.active:
                pos = self.active[token]
                pos.events.extend(tev)
                pos.non_dev_buyers.update(
                    e["actor"] for e in tev if e["is_buy"] and e["actor"] != pos.dev
                )
                self._check_kol_arrival(pos, tev)
                self._update_mcap_extremes(pos, tev)

                # Lazy entry: if we were waiting for non-dev buy
                if pos.entry_block is None:
                    entry_ev = next((e for e in tev
                                     if e["is_buy"] and e["actor"] != pos.dev), None)
                    if entry_ev:
                        if BUNDLE_ENABLED:
                            n_bundle = self._bundle_buyer_count(pos)
                            if n_bundle >= BUNDLE_MAX_NON_DEV:
                                print(f"[BUNDLE] {pos.token[:10]} dev={pos.dev_name} "
                                      f"{n_bundle} non-dev buyers (deferred) — skip")
                                del self.active[token]
                                continue
                        pos.entry_block = entry_ev["block"]
                        pos.entry_time_s = time.time()
                        pos.entry_mcap_usd = self._mcap_usd_at(entry_ev, pos)
                        if pos.entry_mcap_usd and pos.entry_mcap_usd > 0:
                            print(f"[ENTER] {pos.token[:10]} dev={pos.dev_name} "
                                  f"(deferred) entry=${pos.entry_mcap_usd:.0f}")
                        else:
                            del self.active[token]
                            continue

        # Apply exit rules to all active positions (even those with no new events)
        for token, pos in list(self.active.items()):
            exit_info = self._exit_check(pos, current_block)
            if exit_info:
                exit_mcap, reason = exit_info
                self._close(pos, exit_mcap, reason)
                del self.active[token]

        self.last_scanned_block = current_block

    def run(self):
        print(f"LiveTracker started. Poll every {POLL_INTERVAL_S}s. "
              f"Config: dev_score>={MIN_DEV_SCORE}, TP{TAKE_PROFIT_X}x, SL{STOP_LOSS_PCT}%, "
              f"terminal {TERMINAL_T}s.")
        last_heartbeat = 0
        while not self._stop:
            t0 = time.time()
            try:
                self.tick()
            except Exception as e:
                print(f"[tick error] {e}")
            # Heartbeat every 60s
            now = time.time()
            if now - last_heartbeat >= self.heartbeat:
                bnb = f"${self.bnb_price_current:.2f}" if self.bnb_price_current else "n/a"
                print(f"[{_jst()} heartbeat] seen_tokens={len(self.seen_tokens)} "
                      f"active={len(self.active)} closed={self.closed_count} "
                      f"block={self.last_scanned_block} bnb={bnb}")
                last_heartbeat = now
            dt = time.time() - t0
            time.sleep(max(0, POLL_INTERVAL_S - dt))

        # Shutdown: close open positions at last known mcap
        for token, pos in list(self.active.items()):
            if pos.entry_block is None:
                continue
            cur_mcap = pos.entry_mcap_usd
            for e in reversed(pos.events):
                mu = self._mcap_usd_at(e, pos)
                if mu is not None: cur_mcap = mu; break
            self._close(pos, cur_mcap, "shutdown")
        self._csv_f.flush()
        self._csv_f.close()
        print(f"[shutdown complete] closed_count={self.closed_count}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--watchlist", required=True,
                    help="Path to watchlist JSON (from dev_kol_scorer)")
    ap.add_argument("--output", default="/home/kyi/LuminaV2/onchain/live_paper_trades.csv")
    ap.add_argument("--rpc")
    args = ap.parse_args()

    rpc_url = args.rpc
    if not rpc_url:
        env = load_env()
        rpc_url = (env.get("QUICKNODE_RPC_URL") or env.get("QUICKNODE_BSC_RPC_URL")
                   or env.get("QUICK_NODE_BSC_RPC") or "")
    if not rpc_url:
        print("ERROR: RPC URL required (--rpc or QUICKNODE_*_RPC in .env)")
        sys.exit(1)

    rpc = RPC(rpc_url)
    tracker = LiveTracker(args.watchlist, rpc, args.output)
    tracker.run()


if __name__ == "__main__":
    main()
