#!/usr/bin/env python3
"""
live_paper_trading_dclone.py — DCLONE_V1 paper trader with anti-spam filter.

Wraps live_dclone_trader.LiveTracker and overrides:
  - KOL_RUSH counting: uses lumina._kol_clean (132 wallets) instead of the
    polluted hardcoded KOL_WALLETS (which had dev/KOL hybrids inflating count).
  - Quote_in floor: a "KOL early buy" only counts if quote_in >= MIN_KOL_QUOTE_BNB.
  - Self-dev exclusion: dev's own buys never count toward their own token's KOL_RUSH.
  - Spam-dev gate: tokens whose dev wallet is in lumina._spam_devs (75 wallets
    that devved 5+ tokens AND were tagged as KOLs) are dropped before entry.

Backtest comparison (487-day window, SL=70 TP=10x hold=100blk size=0.03 BNB):
  Original DCLONE_V1: 18,112 tokens · 15,400 trades · +$194/day  (95% spam)
  Anti-spam clean:       380 tokens ·    314 trades · +$9.31/day · 74% win

Output: /home/kyi/LuminaV2/onchain/dclone_result/live_paper_trading_dclone.csv

Usage:
  python3 dclone-snipe/tools/live_paper_trading_dclone.py
"""
import argparse
import os
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
sys.path.insert(0, "/home/kyi/LuminaV2/onchain/launchpad-snipe/tools")

import live_dclone_trader as base
from live_dclone_trader import (
    LiveTracker, _jst, load_env,
    EARLY_MOVER_KOL_RUSH_MIN, EARLY_MOVER_KOL_RUSH_BLOCKS,
)
from mcap_lib import RPC

# Min quote_in for a buy to count toward KOL_RUSH (5 mBNB ≈ $3 at $640 BNB).
# Drops dev sock-puppet self-buys (typically 0.001 BNB) and any airdrop residue.
MIN_KOL_QUOTE_BNB = 0.005


class CleanLiveTracker(LiveTracker):
    """LiveTracker with anti-spam filter."""

    def __init__(self, rpc, output_csv, heartbeat_interval=60):
        super().__init__(rpc, output_csv, heartbeat_interval)
        self._load_antispam_sets()

    def _load_antispam_sets(self):
        rows = self.ch.query("SELECT wallet FROM lumina._kol_clean").result_rows
        self.kol_clean = {(r[0] or "").lower() for r in rows}
        rows = self.ch.query("SELECT dev_wallet FROM lumina._spam_devs").result_rows
        self.spam_devs = {(r[0] or "").lower() for r in rows}
        print(f"[anti-spam] _kol_clean={len(self.kol_clean)} clean KOL wallets · "
              f"_spam_devs={len(self.spam_devs)} blacklisted devs · "
              f"min KOL buy={MIN_KOL_QUOTE_BNB} BNB")

    def _process_new_token(self, token, token_events):
        first_buy = next((e for e in token_events if e["is_buy"]), None)
        if not first_buy:
            return
        dev = (first_buy.get("actor") or "").lower()
        if dev in self.spam_devs:
            return  # spam-dev gate
        super()._process_new_token(token, token_events)

    def _count_clean_kols(self, pos) -> set:
        """Distinct clean-KOL early buyers, excluding self-dev and dust buys."""
        dev_lc = (pos.dev or "").lower()
        clean = set()
        for e in pos.events:
            if not e.get("is_buy"):
                continue
            actor = (e.get("actor") or "").lower()
            if actor == dev_lc:
                continue
            if actor not in self.kol_clean:
                continue
            qi_bnb = (e.get("quote_in", 0) or 0) / 1e18
            if qi_bnb < MIN_KOL_QUOTE_BNB:
                continue
            clean.add(actor)
        return clean

    def _check_entry_trigger(self, pos, current_block):
        if base.STRATEGY != "EARLY_MOVER":
            return super()._check_entry_trigger(pos, current_block)

        elapsed_blocks = current_block - pos.create_block
        clean = self._count_clean_kols(pos)
        pos.curated_kol_buyers = clean
        n_kols = len(clean)
        n_buyers = len(pos.non_dev_buyers)
        is_dclone_dev = bool(getattr(pos, "is_a_elite_dev", False))

        in_rush_window = elapsed_blocks <= EARLY_MOVER_KOL_RUSH_BLOCKS
        kol_rush_qualified = n_kols >= EARLY_MOVER_KOL_RUSH_MIN

        if not (is_dclone_dev and kol_rush_qualified):
            if not in_rush_window:
                return False  # past window, no trigger — drop
            return None       # still watching

        if n_buyers < 1:
            return None  # need at least one non-dev buy to size mcap

        # Compute current mcap from latest event
        cur_mcap = pos.first_non_dev_mcap
        for e in reversed(pos.events):
            mu = self._mcap_usd_at(e, pos)
            if mu is not None:
                cur_mcap = mu
                break
        if cur_mcap is None or cur_mcap <= 0:
            return None

        pos.state = "ENTERED"
        pos.entry_block = current_block
        pos.entry_time_s = time.time()
        pos.entry_mcap_usd = cur_mcap
        pos.peak_mcap_seen = cur_mcap
        pos.entry_path = "DCLONE_CLEAN"
        kol_summary = ",".join(sorted(a[2:8] for a in list(clean)[:5]))
        print(f"[{_jst()} ENTER-CLEAN] {pos.token[:10]} dev={pos.dev_name} "
              f"clean_kols={n_kols} buyers={n_buyers} "
              f"kols=[{kol_summary}] entry=${cur_mcap:.0f}")
        return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--output",
                    default="/home/kyi/LuminaV2/onchain/dclone_result/live_paper_trading_dclone.csv")
    ap.add_argument("--rpc")
    ap.add_argument("--wss")
    ap.add_argument("--poll-secs", type=int, default=10,
                    help="block_number poll interval (seconds). Free QN/RPCs: >=10.")
    ap.add_argument("--use-public", action="store_true",
                    help="Use publicnode.com BSC (free, no key) for both RPC and WSS")
    ap.add_argument("--skip-backup-wss", action="store_true", default=True,
                    help="Drop QUICKNODE_BSC_WSS_URL_2 (broken SSL) — default ON")
    args = ap.parse_args()

    env = load_env()
    for k, v in env.items():
        os.environ.setdefault(k, v)

    # Binance dataseed accepts urllib's default UA; publicnode rejects HTTP but
    # serves WSS fine. Mix-and-match for the best free combo.
    PUBLIC_RPC = "https://bsc-dataseed.binance.org/"
    PUBLIC_WSS = "wss://bsc-rpc.publicnode.com"

    if args.use_public:
        rpc_url = args.rpc or PUBLIC_RPC
        os.environ["QUICKNODE_BSC_RPC_URL"]   = rpc_url
        os.environ["QUICKNODE_BSC_WSS_URL"]   = args.wss or PUBLIC_WSS
        os.environ.pop("QUICKNODE_BSC_WSS_URL_2", None)
    else:
        rpc_url = args.rpc or os.environ.get("QUICKNODE_BSC_RPC_URL") \
                  or os.environ.get("QUICKNODE_RPC_URL")
        if args.wss:
            os.environ["QUICKNODE_BSC_WSS_URL"] = args.wss
        if args.skip_backup_wss:
            # The small-newest-uranium backup throws TLSV1_ALERT_INTERNAL_ERROR
            # and burns reconnect attempts against the free-plan request budget.
            os.environ.pop("QUICKNODE_BSC_WSS_URL_2", None)
    if not rpc_url:
        print("ERROR: RPC URL required (--rpc, --use-public, or QUICKNODE_BSC_RPC_URL in .env)")
        sys.exit(1)

    # Tame block_number polling to play nice with free-plan rate limits.
    # WSS is push-based; the 1s default was burning ~86k req/day on RPC alone.
    base.POLL_INTERVAL_S = max(1, args.poll_secs)

    # Stretch WSS reconnect backoff when on QN free-plan: a rejected subscribe
    # ("request limit reached") still consumes credits. 30s default = 2,880
    # rejected attempts/day if WSS dies — bump to 5min so we hammer 1/10th as much.
    if not args.use_public:
        try:
            import wss_listener
            _orig_init = wss_listener.WSSListener.__init__
            def _patched_init(self, *a, **kw):
                kw.setdefault("reconnect_max_s", 300)
                return _orig_init(self, *a, **kw)
            wss_listener.WSSListener.__init__ = _patched_init
        except Exception as e:
            print(f"[wss-patch] WARN — could not bump reconnect_max_s: {e}")

    os.makedirs(os.path.dirname(args.output), exist_ok=True)

    print("=" * 78)
    print("DCLONE_V1 ANTI-SPAM paper trader")
    print(f"  Filter: dev IN B_proven|C_active AND dev NOT IN _spam_devs (75 blacklisted)")
    print(f"  KOL_RUSH: >={EARLY_MOVER_KOL_RUSH_MIN} clean-KOLs in first {EARLY_MOVER_KOL_RUSH_BLOCKS} blocks "
          f"(quote_in >= {MIN_KOL_QUOTE_BNB} BNB, no self-dev)")
    print(f"  Exit: SL=70% TP=10x hold=100blk size=0.03 BNB · 1 gwei gas")
    print(f"  Backtest: 380 tokens / 314 trades / +$9.31 day / 74% win / +$14/trade")
    print(f"  RPC: {rpc_url}")
    print(f"  WSS: {os.environ.get('QUICKNODE_BSC_WSS_URL', '(none)')}")
    print(f"  Poll interval: {base.POLL_INTERVAL_S}s")
    print(f"  Output: {args.output}")
    print("=" * 78)

    rpc = RPC(rpc_url)
    tracker = CleanLiveTracker(rpc, args.output)
    tracker.run()


if __name__ == "__main__":
    main()
