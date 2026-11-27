#!/usr/bin/env python3
"""
live_paper_trade.py — 24/7 paper trading simulator for four.meme snipes.

Reads dev_scores / kol_weights / pair_scores from ClickHouse (`lumina` DB)
and writes closed trades to ClickHouse `trades` table (is_paper=1). The CSV
output is still appended to as a secondary log until the C++ paper trader
ships in Phase F.

Streams PROXY_MANAGER PURCHASE+SALE logs over WSS (eth_subscribe) and ticks
state every POLL_INTERVAL_S (default 1s). Falls back to eth_getLogs if WSS
fails. KOL detection latency: ~0.5s avg (was ~5s under 10s polling).
  1. Look up dev_score in CH. Enter (paper) if score >= MIN_DEV_SCORE.
  2. Track events, apply progressive exit rules (TP, SL, dead_buyers, no_kol,
     terminal, sell-ratio).
  3. Log every closed position to ClickHouse + CSV with realistic PnL.

RPC usage: WSS subscription is push-based (no per-tick getLogs). Backfill
calls only fire on WSS reconnect or boot. Chainlink BNB/USD cached per 500
blocks (~6min).

Usage:
  python3 launchpad-snipe/tools/live_paper_trade.py
  python3 launchpad-snipe/tools/live_paper_trade.py --output /tmp/trades.csv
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
# DCLONE: also pull shared libs from launchpad-snipe (mcap_lib, db, wss_listener)
_SHARED_DIR = "/home/kyi/LuminaV2/onchain/launchpad-snipe/tools"
if _SHARED_DIR not in sys.path:
    sys.path.insert(0, _SHARED_DIR)
from mcap_lib import (
    RPC, PROXY_MANAGER, TOPIC_PURCHASE, TOPIC_SALE,
    parse_trade, mcap_usd_from_trade, INITIAL_RESERVE, TOTAL_SUPPLY,
    TOKEN_MANAGER_HELPER3, SELECTOR_GET_TOKEN_INFO,
)
from db import get_client
try:
    from wss_listener import WSSListener
except Exception:
    WSSListener = None

# ── WINNING STRATEGY: KOL_or_S_5s ──────────────────────────────────────────
# Validated on 16 weeks (2026-W01 through W16): +$102,061 total, +$911/day avg,
# 29.8% win rate, +13.63% ROI on deployed capital. Best week was W15 = $2,613/day.
#
# IMPORTANT: the "5s" / "15s" labels in the historical strategy_sim come from
# the data pipeline that used `cutoff_block = create_block + round(t_sec / 0.75)`
# (mcap_lib computed checkpoints assuming 0.75s/block). So historical:
#   "5s"  = 7  blocks ≈ 3.15 actual seconds  ← what +$102k actually traded
#   "15s" = 20 blocks ≈ 9.00 actual seconds
#
# We use block counts here so live behavior matches the validated backtest
# byte-for-byte regardless of the actual block time on chain.
#
# Strategy:
#   Entry: dev in top-30 by 30d hit_rate. Enter on first non-dev buy.
#   Exit:
#     - If KOL arrived within KOL_FAST_BLOCKS of creation → exit at running peak
#       captured by KOL_CAPTURE × (peak − entry).
#     - Else → exit at create_block + EXIT_BLOCKS.
#     - TP cap at TAKE_PROFIT_X relative to entry.
#     - SL at STOP_LOSS_PCT below entry.
# ── HONEST winning config (validated W01-W17, NO look-ahead bias) ──────────
# Honest backtest with REAL costs (gas $1.92 from sampled tx receipts; size-aware
# bonding-curve slippage; 1% fee/side):
#
#   GOLDEN-PAIR strategy at SIZE=0.07 BNB:
#     1,530 trades · 42.4% win · PF 2.86 · +$11,187 / 17 weeks = +$94/day
#     17 of 17 weeks profitable. Worst week ≈ break-even, best +$1,237.
#     At SIZE=0.10 BNB → +$139/day (clears $100 floor with margin).
#
#   Strategy steps:
#     1. Watch new top-30-dev tokens up to +33 blocks (≈15s)
#     2. KOL must arrive within +33 blocks AND (dev, KOL) ∈ golden_pairs_active
#     3. Skip KOLs in LOSS_KOLS (E/H/I — net negative)
#     4. Enter at current mcap when trigger fires
#     5. Hold max +67 blocks (≈30s)
#        Exit: SL=-10% / TP=20× / trailing-30% from running peak
#
#   Earlier "+$102k/$911-day" claim was 92% look-ahead bias (lifetime peak).
#   See feedback_lookahead_bias.md.

# ── STRATEGY SELECTOR ───────────────────────────────────────────────────────
# DCLONE_V1 — KOL D imitation, B_proven + C_active pool (validated 2026-04-30).
# Filter: tier IN ('B_proven','C_active') AND curated_kols_b10 ≥ 5
# Exit:   SL=70%, TP=10×, hold=100 blocks (~45s), no trail/ladder
# Backtest: 15,400 trades, 48.3% win, $200/day at 0.03 BNB (487-day window)
# OOS:      H1 $109/day, H2 $91/day — robust both halves
# At realistic live latency (EB=15): $145/day backtest → ~$73-100/day expected live
# Disjoint pool from V3 (V3=A_elite, dclone=B_proven+C_active). Run in parallel.
STRATEGY = "EARLY_MOVER"            # reuse code path
STRATEGY_VERSION = "DCLONE_V1"      # banner tag

WATCH_MAX_BLOCKS  = 33     # max wait for entry signal (≈15 actual sec)
EXIT_BLOCKS       = 67     # max hold from creation (≈30 actual sec)

# Defaults for KOL_GATE (legacy)
TRAILING_STOP_PCT = 30.0
TAKE_PROFIT_X     = 20.0
STOP_LOSS_PCT     = 5.0
TRAIL_ARM_RATIO   = 1.20   # trailing stop arms only after running peak ≥ this × entry
LOSS_KOLS         = {"E", "H", "I"}
KELLY_CAP         = 3.0

# ── EARLY_MOVER overrides (active only when STRATEGY == "EARLY_MOVER") ──────
# Validated config from full grid search (W01-W16, 16/16 weeks profitable):
#   Trigger:  uniq non-dev buyers ≥ 3 by t=5s after token creation
#   Entry:    mcap at trigger moment (≈ mcap_t5)
#   Exit:     SL=2%, TP=10×, trail=20% (after +10% peak), hold=30s
EARLY_MOVER_T_SEC          = 5      # observation window — wait this many sec then evaluate
EARLY_MOVER_BUYERS_MIN     = 0      # NO buyer filter — A_elite devs are pre-validated.
EARLY_MOVER_FIRE_FAST      = True   # fire on first event (no wait)
# 2026-04-29 KOL-RUSH + A_elite hybrid strategy. Validated via tools/backtest_v2.py
# at size 0.03 BNB, entry block 10, hold 1000 blocks (~7.5min):
#   Filter: tier='A_elite' OR curated_kols_b10>=8
#   Exit:   SL=30, TP=5×, no trail
#   Result: 8,670 trades over 487 days, 31.6% win, 15.3% ≥5×, $10.52/trade = $187/day
#   OOS:    First half $9.72/trade, Second half $11.37/trade — robust
# vs A_elite-only: $42/day at 0.03 BNB. KOL_RUSH adds 6,500+ new tokens at $11/trade.
EARLY_MOVER_KOL_RUSH_MIN    = 5     # ≥5 curated KOLs in first 10 blocks
EARLY_MOVER_KOL_RUSH_BLOCKS = 10    # window
EARLY_MOVER_SL_PCT          = 70.0  # WIDE SL — DCLONE backtest peak. Most exits are timeouts
                                    # (drift up ~3-6% in 45s post-rush). SL is safety net only.
EARLY_MOVER_TP_X            = 10.0  # WIDE TP — TP rarely fires on B_proven (only 29/15400 in backtest)
EARLY_MOVER_TRAIL_PCT       = 99.0  # disable trail
EARLY_MOVER_TRAIL_ARM       = 100.0 # never arm
if STRATEGY == "EARLY_MOVER":
    STOP_LOSS_PCT     = EARLY_MOVER_SL_PCT
    TAKE_PROFIT_X     = EARLY_MOVER_TP_X
    TRAILING_STOP_PCT = EARLY_MOVER_TRAIL_PCT
    TRAIL_ARM_RATIO   = EARLY_MOVER_TRAIL_ARM
    LOSS_KOLS         = set()
    KELLY_CAP         = 1.0
    EXIT_BLOCKS       = 100         # DCLONE: ~45s. Wider/tighter both lose ~3% PnL.

# ── PARTIAL-LADDER add-on (V3.1, opt-in) ───────────────────────────────────
# 2026-04-30 backtest: when mcap reaches PARTIAL_LADDER_X × entry, sell
# PARTIAL_LADDER_FRAC of position (lock partial). Hold remainder for TP=5×.
# Backtest +5.7% vs V3 baseline (8,670 trades, OOS-validated both halves).
# Set PARTIAL_LADDER_ENABLED=False to revert to pure V3 behavior.
PARTIAL_LADDER_ENABLED = False  # DCLONE: backtest showed flat TP > ladder on B_proven pool
PARTIAL_LADDER_X       = 4.5    # mcap multiplier vs entry that triggers partial
PARTIAL_LADDER_FRAC    = 0.80   # fraction of position to sell at PARTIAL_LADDER_X

# Feature-based Kelly multipliers (S3 — applies only to KOL_GATE strategy).
FEATURE_MULT_ENABLED   = (STRATEGY == "KOL_GATE")
FEATURE_LOW_EM_USD     = 8000.0   # entry mcap below this is golden
FEATURE_LOW_EM_MULT    = 1.5
FEATURE_TOP_KOLS       = {"A", "D"}  # historically strongest avg-PnL/trade
FEATURE_TOP_KOL_MULT   = 1.5
FEATURE_MIN_SECS_KOL   = 6.0      # KOL arrival ≥ this is golden
FEATURE_SECS_MULT      = 1.3
FEATURE_MULT_MAX       = 2.0      # absolute cap on stacked feature multiplier

# Absolute hard cap on position size after Kelly × feature multiplier.
# Without this, a high-PF pair (PF=6 → 3× Kelly) + all features (×2) would size
# 0.60 BNB. Slippage on $4k mcap at 0.60 BNB = ~9.4%/side → ~19% RT, eats the
# typical pump. Cap at 0.30 BNB: still 3× the base, slippage stays under 5%/side.
MAX_POSITION_BNB       = 0.30 if STRATEGY == "KOL_GATE" else 0.03

# Pair filter (only used by KOL_GATE; EARLY_MOVER trades all tokens regardless).
USE_GOLDEN_PAIR_FILTER = (STRATEGY == "KOL_GATE")

# Compatibility for older code paths
KOL_FAST_BLOCKS   = WATCH_MAX_BLOCKS
KOL_CAPTURE       = 0.5

# Top-N hit-rate gate. Both must be true: in top N, AND hit_rate >= MIN_HIT_RATE.
TOP_N_DEVS      = 30
MIN_HIT_RATE    = 0.08   # 8% — matches Dune dev_discovery filter

# Min buyer floor (cheap dead-token kill, very early)
MIN_BUYERS_5S   = 2
MIN_BUYERS_15S  = 5

# ── Cost model — REAL (verified from on-chain tx receipts 2026-04-27) ─────
# Walk-forward out-of-sample (8wk rolling pair discovery, Kelly sizing):
#   0.07 BNB base → $73/day (honest)
#   0.10 BNB base → $104/day (honest, clears $100 floor)
# Kelly sizing: actual_size = SIZE_BNB × min(2.0, max(0.5, pair_PF / 2.0))
# So a PF=4 pair gets 2× size; PF=1.5 gets 0.75×; PF=1.0 (rare) gets 0.5×.
SIZE_BNB        = 0.10 if STRATEGY == "KOL_GATE" else 0.03   # V3 fixed @ 0.03 BNB (user constraint)
FEE_PER_SIDE    = 0.01
SLIP_PER_SIDE   = 0.01            # legacy default; real slip computed at close
GAS_BNB         = 0.00058         # 1 gwei × ~290k gas × 2 tx
                                  # (BSC median is 0.05 gwei now — verified 2026-04-28)
                                  # Old value 0.0029 was 5gwei, 5× too high vs current chain
USE_KELLY_SIZING = (STRATEGY == "KOL_GATE")  # EARLY_MOVER uses fixed size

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
# WSS streaming: 1s tick. WSSListener subscribes to PROXY_MANAGER PURCHASE+SALE
# logs and pushes events into a queue; tick() drains the queue + uses get_logs
# only for backfill on gaps. KOL detection latency drops 10s → ~0.5s avg.
POLL_INTERVAL_S = 1
USE_WSS = True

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

# Auto-merge discovered KOLs from kol_wallets.json (built by discover_kols.py).
# Keeps the original 15 (A-O) and adds top-N high-PnL wallets as K01..KNN.
# File is regenerated when discovery runs; trader picks them up on next restart.
_KOL_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kol_wallets.json")
if os.path.exists(_KOL_FILE):
    try:
        with open(_KOL_FILE) as _f:
            _data = json.load(_f)
        for _addr, _name in _data.get("wallets", {}).items():
            _KOL_WALLETS_lc = _addr.lower()
            if _KOL_WALLETS_lc not in KOL_WALLETS:
                KOL_WALLETS[_KOL_WALLETS_lc] = _name
        print(f"[kol-wallets] loaded {len(KOL_WALLETS)} total ({len(_data.get('wallets', {}))} from {os.path.basename(_KOL_FILE)})")
    except Exception as _e:
        print(f"[kol-wallets] WARN — failed to load {_KOL_FILE}: {_e}")

# Auto-load dev quality tiers from dev_quality.json (built from token_summary).
# Used to filter the universe to known-quality devs (A_elite, B_proven, C_active).
# Without this, EARLY_MOVER watches every random token and triggers on noise.
DEV_QUALITY: dict[str, str] = {}   # dev_wallet (lowercase) → tier (B_proven|C_active)
USE_DEV_QUALITY_FILTER = True
# DCLONE: use dclone_devs.json (B_proven + C_active), NOT dev_quality.json (A_elite)
_DQ_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dclone_devs.json")
if os.path.exists(_DQ_FILE):
    try:
        with open(_DQ_FILE) as _f:
            _dq = json.load(_f)
        for _addr, _info in _dq.get("devs", {}).items():
            DEV_QUALITY[_addr.lower()] = _info.get("tier", "?")
        print(f"[dev-quality] loaded {len(DEV_QUALITY)} DCLONE devs (B_proven + C_active) "
              f"(filter={'ON' if USE_DEV_QUALITY_FILTER else 'OFF'})")
    except Exception as _e:
        print(f"[dev-quality] WARN — failed to load {_DQ_FILE}: {_e}")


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
                 "create_block", "create_time_s", "entry_block", "entry_time_s",
                 "entry_mcap_usd", "is_bnb_quote", "bnb_px_at_create",
                 "max_funds", "V_quote_wei",
                 "events", "non_dev_buyers",
                 "kol_arrived_at_s", "kol_arrived_at_block", "kol_name",
                 "peak_mcap_seen", "low_mcap_seen",
                 "state", "first_non_dev_mcap",
                 # V3 add-ons
                 "is_a_elite_dev", "curated_kol_buyers", "entry_path",
                 # Partial-ladder add-on (gated by PARTIAL_LADDER_ENABLED)
                 "partial_taken", "partial_pnl_bnb", "partial_mcap_usd")

    def __init__(self):
        for slot in self.__slots__:
            setattr(self, slot, None)
        self.events = []
        self.non_dev_buyers = set()
        self.peak_mcap_seen = 0.0
        self.low_mcap_seen = float("inf")
        self.state = "WATCHING"
        self.curated_kol_buyers = set()
        self.is_a_elite_dev = False
        self.entry_path = None
        self.partial_taken = False
        self.partial_pnl_bnb = 0.0
        self.partial_mcap_usd = 0.0


# ── Live tracker ───────────────────────────────────────────────────────────

class LiveTracker:
    def __init__(self, rpc: RPC, output_csv: str, heartbeat_interval: int = 60):
        # ── Load scores + golden pairs from ClickHouse ──────────────────────
        self.ch = get_client()
        self.dev_scores, self.kol_weights, self.pair_scores = self._load_scores_from_ch()
        print(f"Loaded from ClickHouse: {len(self.dev_scores)} devs, "
              f"{len(self.kol_weights)} KOL weights, {len(self.pair_scores)} pairs")

        # Golden (dev, KOL) pairs — real-time gate for live entry.
        # Also store PF per pair for Kelly sizing.
        self.golden_pairs: set[tuple[str, str]] = set()
        self.pair_pf: dict[tuple[str, str], float] = {}
        if USE_GOLDEN_PAIR_FILTER:
            try:
                rows = self.ch.query(
                    "SELECT dev_name, kol_name, profit_factor FROM golden_pairs_active"
                ).result_rows
                self.golden_pairs = {(r[0], r[1]) for r in rows}
                self.pair_pf = {(r[0], r[1]): float(r[2]) for r in rows}
                print(f"[golden-pairs] {len(self.golden_pairs)} active (dev, KOL) pairs from CH "
                      f"(median PF={sorted(self.pair_pf.values())[len(self.pair_pf)//2]:.2f})")
            except Exception as e:
                print(f"[golden-pairs] WARN — failed to load: {e}; trading all pairs")
                self.golden_pairs = set()
                self.pair_pf = {}

        self.rpc = rpc
        self.output_csv = output_csv
        self.heartbeat = heartbeat_interval

        self.seen_tokens  = set()
        self.active: dict[str, Position] = {}
        self.closed_count = 0
        self.last_scanned_block: Optional[int] = None
        self.bnb_price_current: Optional[float] = None
        self.bnb_price_last_refresh = 0.0
        # Real-time dev blacklist
        self.dev_stats: dict[str, dict] = defaultdict(lambda: {"n": 0, "wins": 0, "pnl_bnb": 0.0})
        self.blacklist: set = set()
        self._load_dev_stats_from_ch()
        self._init_output_csv()

        # Token info cache for migration / quote detection
        self._token_info_cache: dict[str, dict] = {}

        # WSS listener — populated in run() if USE_WSS and env URLs available
        self._wss: Optional[WSSListener] = None

        # Shutdown flag
        self._stop = False
        signal.signal(signal.SIGINT,  self._sigterm)
        signal.signal(signal.SIGTERM, self._sigterm)

    def _sigterm(self, *_):
        print("\n[shutdown] closing open positions at current mcap...")
        self._stop = True

    def _load_scores_from_ch(self):
        """Pull dev_scores / kol_weights / pair_scores from the *_latest views.
        Returns three dicts shaped identically to the legacy watchlist JSON.
        """
        dev_scores = {}
        for r in self.ch.query("""
            SELECT dev_name, n_total, n_kol, attract, med_pm, dump_rate, score
            FROM dev_scores_latest
        """).result_rows:
            dev_scores[r[0]] = {
                "n_total": int(r[1]), "n_kol": int(r[2]),
                "attract": float(r[3]), "med_pm": float(r[4]),
                "dump_rate": float(r[5]), "score": float(r[6]),
            }

        # WINNING-STRATEGY eligible set — read from the canonical
        # `weekly_dev_discovery` table (latest week). This is the same top-30
        # list that produced +$102k over 17 weeks of validated history.
        # Falls back to deriving from dev_scores_latest if discovery is empty.
        rows = self.ch.query(
            "SELECT dev_name, week FROM dev_discovery_latest "
            f"ORDER BY rank LIMIT {TOP_N_DEVS}"
        ).result_rows
        if rows:
            self.eligible_devs = {r[0] for r in rows}
            self.eligible_week = rows[0][1]
            source = f"weekly_dev_discovery@{self.eligible_week}"
        else:
            # Fallback: compute from dev_scores
            eligible = []
            for name, s in dev_scores.items():
                if s["n_total"] < 50: continue
                if s["attract"] < MIN_HIT_RATE: continue
                eligible.append((name, s["attract"], s["n_total"]))
            eligible.sort(key=lambda x: (-x[1], -x[2]))
            self.eligible_devs = {name for name, _, _ in eligible[:TOP_N_DEVS]}
            self.eligible_week = "fallback"
            source = "dev_scores_latest (fallback)"
        print(f"[eligible-devs] {len(self.eligible_devs)} devs from {source}: "
              f"{sorted(self.eligible_devs)}")
        kol_weights = {
            r[0]: float(r[1])
            for r in self.ch.query(
                "SELECT kol_name, weight FROM kol_weights_latest"
            ).result_rows
        }
        pair_scores = {}
        for r in self.ch.query("""
            SELECT dev_name, kol_name, n, observed_med, prior, smoothed, confidence
            FROM pair_scores_latest
        """).result_rows:
            pair_scores[f"{r[0]}|{r[1]}"] = {
                "n": int(r[2]), "observed_med": float(r[3]),
                "prior": float(r[4]), "smoothed": float(r[5]),
                "confidence": float(r[6]),
            }
        return dev_scores, kol_weights, pair_scores

    def _load_dev_stats_from_ch(self):
        """Replay paper trades from ClickHouse to rebuild per-dev stats for blacklist."""
        try:
            for r in self.ch.query("""
                SELECT dev_name, pnl_bnb FROM trades WHERE is_paper = 1
            """).result_rows:
                dev_name, pnl = r[0], float(r[1])
                s = self.dev_stats[dev_name]
                s["n"] += 1
                s["pnl_bnb"] += pnl
                if pnl > 0:
                    s["wins"] += 1
        except Exception as e:
            print(f"[warn] _load_dev_stats_from_ch: {e}")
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

    def _is_eligible_dev(self, wallet: str) -> bool:
        """Top-N by 30d hit_rate AND hit_rate >= 8%.
        This matches the winning Dune dev_discovery filter from
        run_weekly_pipeline.py — the strategy that produced +$102k over 16 weeks.
        """
        name = self._dev_name(wallet)
        return name in self.eligible_devs

    def _effective_min_dev_score(self) -> float:
        """No-op now — gate is via _is_eligible_dev (top-N hit_rate).
        Kept for back-compat with any callers that still ref it."""
        return 0.0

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
        """Deprecated under KOL_or_S_5s — exit logic now lives in _exit_check."""
        return (TAKE_PROFIT_X, EXIT_BLOCKS)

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
        """Called when we see a token for the first time.
        Sets up a WATCHING position. Real entry happens when a signal fires
        (KOL within +SIGNAL_KOL_BLOCKS OR mcap pumps ≥SIGNAL_MOM_THRESHOLD by t=5s).
        """
        self.seen_tokens.add(token)

        first_buy = next((e for e in token_events if e["is_buy"]), None)
        if not first_buy:
            return  # first event was a sale — weird, skip

        dev = first_buy["actor"]
        dev_name = self._dev_name(dev)
        dev_score = self._compute_dev_score(dev)

        # Dev universe filter:
        #   KOL_GATE     → top-30 from weekly_dev_discovery
        #   EARLY_MOVER  → dev_quality A/B/C tiers (2,563 quality devs)
        #                  Validated 2026-04-29: top-500 dev had 40% win, unknown 14%.
        #                  Without this filter, ~93% of tokens are noise.
        if STRATEGY == "KOL_GATE" and not self._is_eligible_dev(dev):
            return
        # DCLONE_V1 eligibility: dev must be in B_proven or C_active (our DEV_QUALITY
        # for this strategy). 2,478 devs out of 224k creators — ~1% of universe.
        # If dev isn't in the list, we drop immediately to save memory/CPU.
        is_dclone_dev = (dev.lower() in DEV_QUALITY) if DEV_QUALITY else False
        if STRATEGY == "EARLY_MOVER" and USE_DEV_QUALITY_FILTER and DEV_QUALITY:
            if not is_dclone_dev:
                return  # not a B_proven/C_active dev — skip
        if dev_name in self.blacklist:
            return

        first_non_dev = next((e for e in token_events
                              if e["is_buy"] and e["actor"] != dev), None)

        info = self._token_info_once(token, first_buy["block"])
        if not info:
            return
        if not self.bnb_price_current:
            return

        pos = Position()
        pos.state = "WATCHING"
        pos.token = token
        pos.dev = dev
        pos.dev_name = dev_name
        pos.dev_score = dev_score
        pos.create_block = first_buy["block"]
        pos.create_time_s = time.time()  # local clock; used by EARLY_MOVER trigger
        pos.is_bnb_quote = info["is_bnb_quote"]
        pos.max_funds = info["max_funds"]
        pos.bnb_px_at_create = self.bnb_price_current
        pos.V_quote_wei = self._back_compute_V(first_buy)
        pos.events = list(token_events)
        pos.non_dev_buyers = {e["actor"] for e in token_events
                              if e["is_buy"] and e["actor"] != dev}
        # DCLONE tracking. Reuse field name `is_a_elite_dev` to avoid touching
        # downstream code; semantically it now means "is_dclone_dev" (B_proven|C_active).
        pos.is_a_elite_dev = is_dclone_dev
        pos.curated_kol_buyers = {e["actor"] for e in token_events
                                   if e["is_buy"] and e["actor"] in KOL_WALLETS}

        # Reference mcap for the momentum gate = first non-dev buy mcap.
        # If we don't have one yet, defer; we'll fill on next tick.
        if first_non_dev:
            pos.first_non_dev_mcap = self._mcap_usd_at(first_non_dev, pos)

        # Optional bundle gate
        if BUNDLE_ENABLED:
            n_bundle = self._bundle_buyer_count(pos)
            if n_bundle >= BUNDLE_MAX_NON_DEV:
                print(f"[{_jst()} BUNDLE] {token[:10]} dev={dev_name} "
                      f"{n_bundle} non-dev buyers — skip")
                return

        # Detect any KOL already present in this batch (could trigger entry)
        self._check_kol_arrival(pos, token_events)

        self.active[token] = pos
        tier = DEV_QUALITY.get(dev.lower(), "?")
        print(f"[{_jst()} WATCH] {token[:10]} dev={dev_name}({tier}) "
              f"first_non_dev_mcap=${pos.first_non_dev_mcap or 0:.0f} "
              f"kol={pos.kol_name or '—'}")

    def _check_kol_arrival(self, pos: Position, events: list):
        """Detect a KOL buy. Works in BOTH WATCHING and ENTERED states."""
        if pos.kol_arrived_at_block is not None:
            return  # already detected
        for e in events:
            name = KOL_WALLETS.get(e["actor"])
            if name and e["is_buy"]:
                pos.kol_arrived_at_block = e["block"] - pos.create_block
                pos.kol_arrived_at_s = pos.kol_arrived_at_block * BSC_BLOCK_TIME
                pos.kol_name = name
                return

    def _check_entry_trigger(self, pos: Position, current_block: int) -> bool:
        """For a WATCHING position, decide whether to enter NOW.
        Returns True if entered. Returns False if we should drop. None if keep watching.

        EARLY_MOVER (current default): trigger when ≥EARLY_MOVER_BUYERS_MIN unique
        non-dev buyers seen by t=EARLY_MOVER_T_SEC after creation.
        KOL_GATE (legacy): trigger on tracked KOL buy within WATCH_MAX_BLOCKS,
        gated by LOSS_KOLS + golden_pairs.
        """
        elapsed_blocks = current_block - pos.create_block

        if STRATEGY == "EARLY_MOVER":
            # DCLONE_V1 entry logic: target B_proven + C_active devs WITH KOL_RUSH.
            # NOT A_elite (D's playbook avoids them). Both gates required.
            for e in pos.events:
                if e["is_buy"] and e["actor"] in KOL_WALLETS:
                    pos.curated_kol_buyers.add(e["actor"])

            n_buyers = len(pos.non_dev_buyers)
            n_kols   = len(pos.curated_kol_buyers)
            # is_a_elite_dev is True if dev IS in our B_proven+C_active list (we loaded
            # dclone_devs.json into DEV_QUALITY, so this flag really means "is_dclone_dev")
            is_dclone_dev = getattr(pos, "is_a_elite_dev", False)

            in_rush_window = elapsed_blocks <= EARLY_MOVER_KOL_RUSH_BLOCKS
            kol_rush_qualified = n_kols >= EARLY_MOVER_KOL_RUSH_MIN

            # DCLONE requires BOTH: dev tier AND KOL_RUSH.
            # A_elite devs are NOT in our DEV_QUALITY for this strategy, so they're
            # automatically excluded via is_dclone_dev=False.
            if is_dclone_dev and kol_rush_qualified:
                if n_buyers < 1:
                    return None
                pos.entry_path = "DCLONE"
                # fall through to ENTER
            else:
                # Not yet qualified — keep watching while in rush window
                if not in_rush_window:
                    return False  # past rush window, no qualifier — drop
                return None
            # fall through to ENTER block below
        else:
            # KOL_GATE: original logic
            if elapsed_blocks > WATCH_MAX_BLOCKS:
                return False
            if pos.kol_arrived_at_block is None:
                return None
            if pos.kol_arrived_at_block > WATCH_MAX_BLOCKS:
                return False
            if pos.kol_name in LOSS_KOLS:
                return False
            if USE_GOLDEN_PAIR_FILTER and self.golden_pairs:
                if (pos.dev_name, pos.kol_name) not in self.golden_pairs:
                    return False

        # Compute current mcap (latest observed event mcap)
        cur_mcap = pos.first_non_dev_mcap
        for e in reversed(pos.events):
            mu = self._mcap_usd_at(e, pos)
            if mu is not None:
                cur_mcap = mu
                break
        if cur_mcap is None or cur_mcap <= 0:
            return None  # wait for more data

        # ── ENTER ──
        pos.state = "ENTERED"
        pos.entry_block = current_block
        pos.entry_time_s = time.time()
        pos.entry_mcap_usd = cur_mcap
        pos.peak_mcap_seen = cur_mcap

        if STRATEGY == "EARLY_MOVER":
            kol_str = (f"KOL={pos.kol_name}@+{pos.kol_arrived_at_block}blk"
                       if pos.kol_name else "KOL=—")
            print(f"[{_jst()} ENTER-EM] {pos.token[:10]} dev={pos.dev_name} "
                  f"buyers={len(pos.non_dev_buyers)} {kol_str} "
                  f"entry=${pos.entry_mcap_usd:.0f}")
        else:
            print(f"[{_jst()} ENTER] {pos.token[:10]} dev={pos.dev_name} "
                  f"KOL={pos.kol_name}@+{pos.kol_arrived_at_block}blk "
                  f"entry=${pos.entry_mcap_usd:.0f}")
        return True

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
        """Return (exit_mcap_usd, reason) if exit triggered, else None.

        HONEST exit (validated W01-W17 with no look-ahead bias):
          - SL at -STOP_LOSS_PCT from entry (10%)
          - TP cap at TAKE_PROFIT_X (20×)
          - Trailing stop: after running peak hits ≥1.2× entry,
            exit when current mcap drops TRAILING_STOP_PCT% below running peak
          - Hard timeout at +EXIT_BLOCKS from creation (≈30s)
        """
        if pos.entry_block is None:
            return None
        elapsed_blocks = current_block - pos.create_block

        # Current mcap = latest event's mcap
        cur_mcap = pos.entry_mcap_usd
        for e in reversed(pos.events):
            mu = self._mcap_usd_at(e, pos)
            if mu is not None:
                cur_mcap = mu
                break

        # Update running peak
        if cur_mcap and cur_mcap > pos.peak_mcap_seen:
            pos.peak_mcap_seen = cur_mcap

        ratio = cur_mcap / pos.entry_mcap_usd

        # 0. Partial-ladder side-effect (V3.1 add-on, opt-in via flag).
        # Triggers ONCE when mcap crosses PARTIAL_LADDER_X. Marks partial_taken
        # and records the partial-sell mcap. Does NOT exit — position stays
        # open with reduced effective size; final close happens via SL/TP/etc.
        if (PARTIAL_LADDER_ENABLED and not pos.partial_taken
                and ratio >= PARTIAL_LADDER_X):
            pos.partial_taken = True
            pos.partial_mcap_usd = cur_mcap
            print(f"[{_jst()} PARTIAL] {pos.token[:10]} "
                  f"mcap=${cur_mcap:.0f} ({ratio:.2f}x) "
                  f"selling {PARTIAL_LADDER_FRAC*100:.0f}%")

        # 1. Stop loss
        if ratio <= 1 - STOP_LOSS_PCT / 100:
            return (cur_mcap, f"SL{STOP_LOSS_PCT}%")

        # 2. Take profit cap
        if ratio >= TAKE_PROFIT_X:
            return (pos.entry_mcap_usd * TAKE_PROFIT_X, f"TP{TAKE_PROFIT_X:.0f}x")

        # 3. Trailing stop — only after running peak ≥ TRAIL_ARM_RATIO × entry.
        #    Exit when current mcap drops TRAILING_STOP_PCT% below the running peak.
        if pos.peak_mcap_seen >= pos.entry_mcap_usd * TRAIL_ARM_RATIO:
            trail_target = pos.peak_mcap_seen * (1 - TRAILING_STOP_PCT / 100)
            if cur_mcap <= trail_target:
                return (cur_mcap, f"trail-{TRAILING_STOP_PCT:.0f}%(peak={pos.peak_mcap_seen/pos.entry_mcap_usd:.2f}x)")

        # 4. Hard timeout at +EXIT_BLOCKS from creation
        if elapsed_blocks >= EXIT_BLOCKS:
            return (cur_mcap, f"+{EXIT_BLOCKS}blk")

        return None

    def _close(self, pos: Position, exit_mcap_usd: float, reason: str):
        # Kelly-style position size: scale base SIZE_BNB by pair PF.
        # PF=6 → 3.0× base. PF=4 → 2.0× base. PF=1.5 → 0.75× base.
        actual_size = SIZE_BNB
        if USE_KELLY_SIZING:
            pf = self.pair_pf.get((pos.dev_name, pos.kol_name or ""), 1.0)
            actual_size = SIZE_BNB * min(KELLY_CAP, max(0.5, pf / 2.0))

        # Feature-based Kelly multiplier (S3 variant). Multiplicative bonuses on
        # high-confidence trades; stays in volume but sizes up the best setups.
        if FEATURE_MULT_ENABLED:
            feat_mult = 1.0
            if pos.entry_mcap_usd and pos.entry_mcap_usd < FEATURE_LOW_EM_USD:
                feat_mult *= FEATURE_LOW_EM_MULT
            if pos.kol_name in FEATURE_TOP_KOLS:
                feat_mult *= FEATURE_TOP_KOL_MULT
            if pos.kol_arrived_at_s is not None and pos.kol_arrived_at_s >= FEATURE_MIN_SECS_KOL:
                feat_mult *= FEATURE_SECS_MULT
            feat_mult = min(FEATURE_MULT_MAX, max(0.5, feat_mult))
            actual_size *= feat_mult

        # Hard cap final position size — bounds slippage tail risk in live
        actual_size = min(MAX_POSITION_BNB, actual_size)

        # PnL with REAL costs: 1% fee/side + size-aware bonding-curve slippage + real gas.
        bnb_price = self.bnb_price_current or 640.0
        gross_ratio = exit_mcap_usd / pos.entry_mcap_usd

        if PARTIAL_LADDER_ENABLED and pos.partial_taken:
            # Combined PnL: partial-fraction sold at partial_mcap, remainder at exit.
            partial_size = actual_size * PARTIAL_LADDER_FRAC
            remain_size  = actual_size * (1 - PARTIAL_LADDER_FRAC)
            # Partial leg
            V_partial = pos.partial_mcap_usd / bnb_price
            slip_in_p  = min(0.5, partial_size / (pos.entry_mcap_usd / bnb_price)) \
                         if pos.entry_mcap_usd > 0 else 0.5
            slip_out_p = min(0.5, partial_size / V_partial) if V_partial > 0 else 0.5
            partial_ratio = pos.partial_mcap_usd / pos.entry_mcap_usd
            partial_net = partial_ratio * (1 - FEE_PER_SIDE - slip_in_p) * (1 - FEE_PER_SIDE - slip_out_p)
            partial_pnl_bnb = partial_size * partial_net - partial_size
            # Remainder leg
            V_bnb_entry = pos.entry_mcap_usd / bnb_price
            V_bnb_exit  = exit_mcap_usd      / bnb_price
            slip_in_r  = min(0.5, remain_size / V_bnb_entry) if V_bnb_entry > 0 else 0.5
            slip_out_r = min(0.5, remain_size / V_bnb_exit)  if V_bnb_exit  > 0 else 0.5
            remain_net = gross_ratio * (1 - FEE_PER_SIDE - slip_in_r) * (1 - FEE_PER_SIDE - slip_out_r)
            remain_pnl_bnb = remain_size * remain_net - remain_size
            # Total: partial + remainder − 2× gas (entry tx + partial-sell tx + final close = 3 tx, but
            # the entry gas is already paid; we charge gas for partial-sell AND final close = 2× GAS_BNB)
            pnl_bnb = partial_pnl_bnb + remain_pnl_bnb - 2 * GAS_BNB
            pos.partial_pnl_bnb = partial_pnl_bnb
        else:
            V_bnb_entry = pos.entry_mcap_usd / bnb_price
            V_bnb_exit  = exit_mcap_usd      / bnb_price
            slip_in  = min(0.5, actual_size / V_bnb_entry) if V_bnb_entry > 0 else 0.5
            slip_out = min(0.5, actual_size / V_bnb_exit)  if V_bnb_exit  > 0 else 0.5
            net_ratio = gross_ratio * (1 - FEE_PER_SIDE - slip_in) * (1 - FEE_PER_SIDE - slip_out)
            pnl_bnb   = actual_size * net_ratio - actual_size - GAS_BNB
        pnl_usd     = pnl_bnb * (self.bnb_price_current or 640.0)
        hold_s      = (time.time() - pos.entry_time_s) if pos.entry_time_s else 0
        closed_ts   = int(time.time())
        low_seen    = pos.low_mcap_seen if pos.low_mcap_seen != float("inf") else None

        # CSV row (back-compat secondary log)
        row = {
            "closed_at_ts":     closed_ts,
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
            "low_mcap_seen":    round(low_seen, 2) if low_seen is not None else "",
            "exit_reason":      reason,
            "kol_name":         pos.kol_name or "",
            "secs_to_kol":      round(pos.kol_arrived_at_s, 1) if pos.kol_arrived_at_s else "",
            "n_non_dev_buyers": len(pos.non_dev_buyers),
            "is_bnb_quote":     int(bool(pos.is_bnb_quote)),
            "migrated_guess":   "",
            "gross_pct":        round((gross_ratio - 1) * 100, 2),
            "net_pnl_pct":      round((pnl_bnb / actual_size) * 100, 2),
            "pnl_bnb":          round(pnl_bnb, 6),
            "pnl_usd":          round(pnl_usd, 2),
        }
        self._csv_w.writerow(row)
        self.closed_count += 1
        if self.closed_count % LOG_FLUSH_EVERY == 0:
            self._csv_f.flush()

        # ClickHouse row (canonical store)
        try:
            self.ch.insert("trades", [(
                datetime.fromtimestamp(closed_ts, tz=timezone.utc),
                (pos.token or "").lower(),
                (pos.dev or "").lower(),
                pos.dev_name or "",
                float(pos.dev_score) if pos.dev_score is not None else None,
                int(pos.create_block) if pos.create_block is not None else None,
                int(pos.entry_block)  if pos.entry_block  is not None else None,
                float(hold_s),
                float(pos.entry_mcap_usd),
                float(exit_mcap_usd),
                float(pos.peak_mcap_seen) if pos.peak_mcap_seen else None,
                float(low_seen) if low_seen is not None else None,
                reason,
                pos.kol_name,
                float(pos.kol_arrived_at_s) if pos.kol_arrived_at_s else None,
                int(len(pos.non_dev_buyers)),
                int(bool(pos.is_bnb_quote)),
                float((gross_ratio - 1) * 100),
                float((pnl_bnb / actual_size) * 100),
                float(pnl_bnb),
                float(pnl_usd),
                1,                      # is_paper
                None,                   # tx_hash
                None,                   # gas_paid_bnb
            )], column_names=[
                "closed_at_ts", "token_addr", "dev_wallet", "dev_name", "dev_score",
                "create_block", "entry_block", "hold_seconds", "entry_mcap_usd",
                "exit_mcap_usd", "peak_mcap_seen", "low_mcap_seen", "exit_reason",
                "kol_name", "secs_to_kol", "n_non_dev_buyers", "is_bnb_quote",
                "gross_pct", "net_pnl_pct", "pnl_bnb", "pnl_usd",
                "is_paper", "tx_hash", "gas_paid_bnb",
            ])
        except Exception as e:
            print(f"  [warn] CH trades insert failed: {e}")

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
            # No new block, but WSS may have pushed events between blocks
            current_block = self.last_scanned_block

        # ── Event source: WSS queue (preferred) + get_logs backfill ─────────
        # Backfill only when WSS is unhealthy. Healthy = connected AND has
        # pushed an event in the last WSS_STALE_S seconds (otherwise events
        # are silently being dropped despite a live socket).
        events: list[dict] = []
        now = time.time()
        wss_alive = self._wss is not None and self._wss.connected
        wss_fresh = wss_alive and (
            self._wss.last_event_ts == 0  # just started, give grace
            or (now - self._wss.last_event_ts) < 30  # 30s stale threshold
        )
        if self._wss is not None:
            for lg in self._wss.drain():
                e = parse_trade(lg)
                if e: events.append(e)
        # Backfill (eth_getLogs) only when WSS is dead or stale. Always covers
        # boot/warmup since wss_fresh is False until the first event arrives.
        if (not wss_fresh) and current_block > self.last_scanned_block:
            try:
                logs = self.rpc.get_logs(
                    PROXY_MANAGER, [[TOPIC_PURCHASE, TOPIC_SALE]],
                    self.last_scanned_block + 1, current_block,
                    max_chunk=2000,
                )
                for lg in logs:
                    e = parse_trade(lg)
                    if e: events.append(e)
            except Exception as e:
                print(f"  [warn] backfill get_logs fail: {e}")

        # De-dup by (tx_hash, log_index) — defensive in case of overlap
        seen_keys = set()
        deduped = []
        for e in events:
            k = (e.get("tx_hash", "").lower(), e.get("log_index"))
            if k in seen_keys: continue
            seen_keys.add(k)
            deduped.append(e)
        events = deduped
        events.sort(key=lambda e: (e["block"], e["log_index"]))

        # Group by token
        by_token: dict[str, list] = defaultdict(list)
        for e in events:
            by_token[e["token"]].append(e)

        # Process new tokens (creates WATCHING positions)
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
                if pos.state == "ENTERED":
                    self._update_mcap_extremes(pos, tev)
                # Backfill first_non_dev_mcap if we missed it earlier
                if pos.first_non_dev_mcap is None:
                    fb = next((e for e in tev
                               if e["is_buy"] and e["actor"] != pos.dev), None)
                    if fb:
                        pos.first_non_dev_mcap = self._mcap_usd_at(fb, pos)

        # Drive WATCHING → ENTERED transitions, and ENTERED → exit
        for token, pos in list(self.active.items()):
            if pos.state == "WATCHING":
                trig = self._check_entry_trigger(pos, current_block)
                if trig is False:
                    # Watch timeout — drop without trading
                    elapsed_blocks = current_block - pos.create_block
                    if elapsed_blocks > WATCH_MAX_BLOCKS:
                        print(f"[{_jst()} TIMEOUT] {pos.token[:10]} dev={pos.dev_name} "
                              f"+{elapsed_blocks}blk no signal — drop")
                        del self.active[token]
                # If trig is True, position is now ENTERED — exit logic below
                # picks it up next tick.
            elif pos.state == "ENTERED":
                exit_info = self._exit_check(pos, current_block)
                if exit_info:
                    exit_mcap, reason = exit_info
                    self._close(pos, exit_mcap, reason)
                    del self.active[token]

        self.last_scanned_block = current_block

    def run(self):
        kelly_str = "Kelly: size × min(2, max(0.5, PF/2))" if USE_KELLY_SIZING else "FIXED size"
        feat_str = (f"FeatureMult: em<${FEATURE_LOW_EM_USD:.0f} ×{FEATURE_LOW_EM_MULT} · "
                    f"kol∈{sorted(FEATURE_TOP_KOLS)} ×{FEATURE_TOP_KOL_MULT} · "
                    f"secs≥{FEATURE_MIN_SECS_KOL} ×{FEATURE_SECS_MULT} (cap {FEATURE_MULT_MAX}×)"
                   ) if FEATURE_MULT_ENABLED else "no feature mult"

        # ── Start WSS listener (if enabled and configured) ──────────────────
        if USE_WSS and WSSListener is not None:
            wss_url  = os.getenv("QUICKNODE_BSC_WSS_URL")  or os.getenv("QUICKNODE_WSS_URL")
            wss_url2 = os.getenv("QUICKNODE_BSC_WSS_URL_2")
            if wss_url:
                try:
                    self._wss = WSSListener(wss_url, wss_url2,
                                            address=PROXY_MANAGER,
                                            topics_or=[TOPIC_PURCHASE, TOPIC_SALE])
                    self._wss.start()
                    # give the subscribe ack a moment to land before claiming "WSS ON"
                    time.sleep(1.5)
                    print(f"  WSS streaming: ON (poll every {POLL_INTERVAL_S}s, drain queue)")
                except Exception as e:
                    print(f"  WSS streaming: OFF — init failed: {e}; falling back to get_logs polling")
                    self._wss = None
            else:
                print(f"  WSS streaming: OFF — no QUICKNODE_BSC_WSS_URL in env; using {POLL_INTERVAL_S}s get_logs poll")
        else:
            print(f"  WSS streaming: OFF (USE_WSS={USE_WSS}); using {POLL_INTERVAL_S}s get_logs poll")

        print(f"Strategy: {STRATEGY} {STRATEGY_VERSION}  ·  Base size: {SIZE_BNB} BNB ({kelly_str})")
        if STRATEGY == "EARLY_MOVER" and STRATEGY_VERSION == "DCLONE_V1":
            print(f"  DCLONE entry: dev IN B_proven|C_active AND ≥{EARLY_MOVER_KOL_RUSH_MIN} curated KOLs by block {EARLY_MOVER_KOL_RUSH_BLOCKS}")
            print(f"  DCLONE exit:  SL={EARLY_MOVER_SL_PCT}% TP={EARLY_MOVER_TP_X}× hold={EXIT_BLOCKS}blk (~{EXIT_BLOCKS*0.45:.0f}s)")
            print(f"  Backtest: 15,400 trades / 487d, 48.3% win, $200/day @ 0.03 BNB (EB=10)")
            print(f"  At realistic live latency (EB=15): $145/day backtest → ~$73-100/day live target")
        elif STRATEGY == "EARLY_MOVER" and STRATEGY_VERSION == "V3":
            print(f"  V3 entry: A_elite OR ≥{EARLY_MOVER_KOL_RUSH_MIN} curated KOLs by block {EARLY_MOVER_KOL_RUSH_BLOCKS}")
            print(f"  V3 exit:  SL={EARLY_MOVER_SL_PCT}% TP={EARLY_MOVER_TP_X}× hold={EXIT_BLOCKS}blk (~{EXIT_BLOCKS*0.45/60:.1f}min)")
            if PARTIAL_LADDER_ENABLED:
                print(f"  V3.1 partial-ladder: sell {PARTIAL_LADDER_FRAC*100:.0f}% at {PARTIAL_LADDER_X:.2f}× "
                      f"(backtest +5.7% vs V3, OOS-validated)")
        if STRATEGY == "EARLY_MOVER":
            fire_mode = "FIRE_FAST" if EARLY_MOVER_FIRE_FAST else f"wait t={EARLY_MOVER_T_SEC}s"
            print(f"  Trigger: ≥{EARLY_MOVER_BUYERS_MIN} unique non-dev buyers by t≤{EARLY_MOVER_T_SEC}s · mode={fire_mode}")
            if USE_DEV_QUALITY_FILTER and DEV_QUALITY:
                print(f"  Universe: {len(DEV_QUALITY)} quality devs (A/B/C tiers, 2026-04-29 data-driven)")
            else:
                print(f"  Universe: ALL devs (no quality filter)")
            print(f"  Exit:  SL={STOP_LOSS_PCT}% · TP={TAKE_PROFIT_X}× · "
                  f"trail-{TRAILING_STOP_PCT}% (after peak ≥{TRAIL_ARM_RATIO:.2f}× entry) · "
                  f"max +{EXIT_BLOCKS}blk hold")
            print(f"  Backtest validated 2026-04-29: 24K trades, 36% win, +$204/day (260d, 50M blocks)")
        else:
            print(f"  {feat_str}")
            print(f"  Strategy: GOLDEN-PAIR + KOL + Kelly (walk-forward $104/day at 0.10 BNB)")
            print(f"    Watch +{WATCH_MAX_BLOCKS} blocks (~{WATCH_MAX_BLOCKS*BSC_BLOCK_TIME:.1f}s) for KOL")
            print(f"    {len(self.golden_pairs)} golden pairs · drop KOLs {sorted(LOSS_KOLS)}")
            print(f"  Exit: SL={STOP_LOSS_PCT}% · TP={TAKE_PROFIT_X}× · trail-{TRAILING_STOP_PCT}% "
                  f"· max +{EXIT_BLOCKS}blk hold")
            print(f"  Top-{TOP_N_DEVS} devs from weekly_dev_discovery@{self.eligible_week}")
        print(f"  Cost: 1% fee + size-aware slip + ${GAS_BNB*640:.2f} gas per trade")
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
                wss_str = ""
                if self._wss is not None:
                    age = (now - self._wss.last_event_ts) if self._wss.last_event_ts else None
                    age_s = f"{age:.0f}s ago" if age is not None else "n/a"
                    wss_str = (f" wss={'UP' if self._wss.connected else 'DOWN'} "
                               f"events={self._wss.events_received} reconnects={self._wss.reconnects} last_evt={age_s}")
                print(f"[{_jst()} heartbeat] seen_tokens={len(self.seen_tokens)} "
                      f"active={len(self.active)} closed={self.closed_count} "
                      f"block={self.last_scanned_block} bnb={bnb}{wss_str}")
                last_heartbeat = now
            dt = time.time() - t0
            time.sleep(max(0, POLL_INTERVAL_S - dt))

        # Stop WSS listener
        if self._wss is not None:
            self._wss.stop()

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
    ap.add_argument("--output", default="/home/kyi/LuminaV2/onchain/dclone_result/live_paper_trades.csv",
                    help="CSV path for trade log (DCLONE_V1 KOL D imitation)")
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
    tracker = LiveTracker(rpc, args.output)
    tracker.run()


if __name__ == "__main__":
    main()
