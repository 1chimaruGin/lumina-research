"""
migrate_cache.py — One-shot migration of legacy JSON cache + CSV trades into
ClickHouse. Run once after the cold scan completes.

Sources:
  /home/kyi/LuminaV2/onchain/cache/daily_retrain_summaries.json    → lumina.tokens
                                                          + lumina.scan_state
  /home/kyi/LuminaV2/onchain/watchlist_DAILY.json                  → dev_scores,
                                                            kol_weights,
                                                            pair_scores
  /home/kyi/LuminaV2/onchain/live_paper_trades.csv  (if present)   → trades (is_paper=1)

Idempotent: re-running won't double-insert because tables that need it use
ReplacingMergeTree and we always overwrite scan_state by key. The trades table
is append-only — re-running would duplicate trades, so it bails out if the
target table already has rows imported with the migration tag.

Usage:
    python3 launchpad-snipe/tools/migrate_cache.py
    python3 launchpad-snipe/tools/migrate_cache.py --dry-run
    python3 launchpad-snipe/tools/migrate_cache.py --skip-trades
"""
import argparse
import csv
import json
import os
import sys
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from db import get_client

CACHE_PATH     = "/home/kyi/LuminaV2/onchain/cache/daily_retrain_summaries.json"
WATCHLIST_PATH = "/home/kyi/LuminaV2/onchain/watchlist_DAILY.json"
TRADES_CSV     = "/home/kyi/LuminaV2/onchain/live_paper_trades.csv"

# Days window used when this watchlist was trained (matches start_paper_trader.sh).
DEFAULT_DEV_WINDOW  = 5
DEFAULT_KOL_WINDOW  = 30
DEFAULT_PAIR_WINDOW = 14


def _ts(s):
    """Return DateTime-acceptable value (Python datetime) from epoch int."""
    if not s:
        return datetime(1970, 1, 1, tzinfo=timezone.utc)
    return datetime.fromtimestamp(int(s), tz=timezone.utc)


def _date(s):
    """Return Python date from YYYY-MM-DD string, fallback epoch start."""
    if not s:
        return datetime(1970, 1, 1).date()
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except Exception:
        return datetime(1970, 1, 1).date()


def migrate_tokens(client, cache: dict, dry_run: bool):
    tokens = cache.get("tokens", {})
    info_cache = cache.get("info_cache", {})

    rows = []
    bad = 0
    for t_addr, s in tokens.items():
        # Schema requires create_ts, create_day_jst, etc. — coerce missing values.
        try:
            row = (
                str(t_addr).lower(),
                str(s.get("dev") or "").lower(),
                str(s.get("dev_name") or ""),
                int(s.get("create_block") or 0),
                _ts(s.get("create_ts")),
                _date(s.get("create_day_jst")),
                int(bool(s.get("has_kol"))),
                s.get("kol"),
                float(s["secs_to_kol"]) if s.get("secs_to_kol") is not None else None,
                float(s["entry_mcap"]) if s.get("entry_mcap")  is not None else None,
                float(s["peak_mcap"])  if s.get("peak_mcap")   is not None else None,
                float(s["final_mcap"]) if s.get("final_mcap")  is not None else None,
                float(s["peak_mult"])  if s.get("peak_mult")   is not None else None,
                int(bool(s.get("is_dump"))),
                int(bool(s.get("is_big_dump"))),
                int(s.get("n_non_dev_buys") or 0),
                (1 if info_cache.get(t_addr) else 0) if t_addr in info_cache else None,
                datetime.now(timezone.utc),
            )
            rows.append(row)
        except Exception as e:
            bad += 1
            if bad <= 3:
                print(f"  skip token {t_addr}: {e}")

    print(f"tokens: prepared {len(rows)} rows ({bad} skipped)")

    if dry_run:
        print("  [dry-run] not inserting")
        return

    columns = [
        "token_addr", "dev_wallet", "dev_name", "create_block", "create_ts",
        "create_day_jst", "has_kol", "kol_name", "secs_to_kol", "entry_mcap",
        "peak_mcap", "final_mcap", "peak_mult", "is_dump", "is_big_dump",
        "n_non_dev_buys", "is_bnb_quote", "updated_at",
    ]
    BATCH = 20000
    t0 = time.time()
    for i in range(0, len(rows), BATCH):
        client.insert("tokens", rows[i:i+BATCH], column_names=columns)
        print(f"  inserted {min(i+BATCH, len(rows))}/{len(rows)}  "
              f"({time.time()-t0:.1f}s)")
    print(f"tokens: done in {time.time()-t0:.1f}s")


def migrate_scan_state(client, cache: dict, dry_run: bool):
    rows = [
        ("last_scanned_block", str(cache.get("last_scanned_block") or 0),
         datetime.now(timezone.utc)),
        ("last_scanned_ts",    str(cache.get("last_scanned_ts") or 0),
         datetime.now(timezone.utc)),
    ]
    print(f"scan_state: {rows}")
    if dry_run:
        print("  [dry-run] not inserting")
        return
    client.insert("scan_state", rows, column_names=["key", "value", "updated_at"])


def migrate_watchlist(client, watchlist: dict, dry_run: bool):
    now = datetime.now(timezone.utc)
    dev_window  = watchlist.get("trained_on", {}).get("days_dev",  DEFAULT_DEV_WINDOW)
    kol_window  = watchlist.get("trained_on", {}).get("days_kol",  DEFAULT_KOL_WINDOW)
    pair_window = watchlist.get("trained_on", {}).get("days_pair", DEFAULT_PAIR_WINDOW)

    # ── dev_scores ──
    dev_rows = []
    for dev, s in watchlist.get("dev_scores", {}).items():
        dev_rows.append((
            dev,
            int(s.get("n_total") or 0),
            int(s.get("n_kol") or 0),
            float(s.get("attract") or 0.0),
            float(s.get("med_pm") or 0.0),
            float(s.get("dump_rate") or 0.0),
            float(s.get("score") or 0.0),
            int(dev_window),
            now,
        ))

    # ── kol_weights ──
    # Watchlist stores only {kol_name: weight_float}; richer fields not preserved.
    # Set median/n_samples to 0 on migration; next retrain will populate properly.
    kol_rows = []
    for kol, w in watchlist.get("kol_weights", {}).items():
        kol_rows.append((
            kol, 0, 0.0, float(w), int(kol_window), now,
        ))

    # ── pair_scores ──
    # Keys are "dev|kol"
    pair_rows = []
    for k, s in watchlist.get("pair_scores", {}).items():
        if "|" not in k:
            continue
        dev, kol = k.split("|", 1)
        pair_rows.append((
            dev, kol,
            int(s.get("n") or 0),
            float(s.get("observed_med") or 0.0),
            float(s.get("prior") or 0.0),
            float(s.get("smoothed") or 0.0),
            float(s.get("confidence") or 0.0),
            int(pair_window), now,
        ))

    print(f"dev_scores: {len(dev_rows)}  kol_weights: {len(kol_rows)}  "
          f"pair_scores: {len(pair_rows)}")

    if dry_run:
        print("  [dry-run] not inserting")
        return

    client.insert("dev_scores", dev_rows, column_names=[
        "dev_name", "n_total", "n_kol", "attract", "med_pm",
        "dump_rate", "score", "days_window", "computed_at",
    ])
    client.insert("kol_weights", kol_rows, column_names=[
        "kol_name", "n_samples", "median_peak_mult", "weight",
        "days_window", "computed_at",
    ])
    client.insert("pair_scores", pair_rows, column_names=[
        "dev_name", "kol_name", "n", "observed_med", "prior",
        "smoothed", "confidence", "days_window", "computed_at",
    ])


def migrate_trades(client, csv_path: str, dry_run: bool):
    if not os.path.exists(csv_path):
        print(f"trades: {csv_path} not found, skipping")
        return

    # Idempotency: if any trades already imported (closed_at_ts within last 60 days
    # AND is_paper=1), bail to avoid double-insert.
    existing = client.query(
        "SELECT count() FROM trades WHERE is_paper = 1"
    ).result_rows[0][0]
    if existing > 0:
        print(f"trades: {existing} paper rows already in DB — skipping CSV import "
              f"(use --reset-trades to wipe and re-import)")
        return

    rows = []
    with open(csv_path, newline="") as f:
        for r in csv.DictReader(f):
            try:
                rows.append((
                    _ts(r.get("closed_at_ts")),
                    str(r.get("token") or "").lower(),
                    str(r.get("dev_wallet") or "").lower(),
                    str(r.get("dev_name") or ""),
                    float(r["dev_score"]) if r.get("dev_score") not in (None, "") else None,
                    int(r["create_block"])  if r.get("create_block")  not in (None, "") else None,
                    int(r["entry_block"])   if r.get("entry_block")   not in (None, "") else None,
                    float(r.get("hold_seconds") or 0.0),
                    float(r.get("entry_mcap_usd") or 0.0),
                    float(r.get("exit_mcap_usd") or 0.0),
                    float(r["peak_mcap_seen"]) if r.get("peak_mcap_seen") not in (None, "") else None,
                    float(r["low_mcap_seen"])  if r.get("low_mcap_seen")  not in (None, "") else None,
                    str(r.get("exit_reason") or ""),
                    r.get("kol_name") or None,
                    float(r["secs_to_kol"]) if r.get("secs_to_kol") not in (None, "") else None,
                    int(r["n_non_dev_buyers"]) if r.get("n_non_dev_buyers") not in (None, "") else None,
                    int(r["is_bnb_quote"]) if r.get("is_bnb_quote") not in (None, "") else None,
                    float(r.get("gross_pct") or 0.0),
                    float(r.get("net_pnl_pct") or 0.0),
                    float(r.get("pnl_bnb") or 0.0),
                    float(r.get("pnl_usd") or 0.0),
                    1,                                    # is_paper
                    None,                                 # tx_hash
                    None,                                 # gas_paid_bnb
                ))
            except Exception as e:
                print(f"  skip trade row: {e}")

    print(f"trades: prepared {len(rows)} rows")
    if dry_run:
        print("  [dry-run] not inserting")
        return

    client.insert("trades", rows, column_names=[
        "closed_at_ts", "token_addr", "dev_wallet", "dev_name", "dev_score",
        "create_block", "entry_block", "hold_seconds", "entry_mcap_usd",
        "exit_mcap_usd", "peak_mcap_seen", "low_mcap_seen", "exit_reason",
        "kol_name", "secs_to_kol", "n_non_dev_buyers", "is_bnb_quote",
        "gross_pct", "net_pnl_pct", "pnl_bnb", "pnl_usd",
        "is_paper", "tx_hash", "gas_paid_bnb",
    ])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true",
                    help="Read inputs and report row counts; do not insert.")
    ap.add_argument("--skip-tokens",   action="store_true")
    ap.add_argument("--skip-watchlist", action="store_true")
    ap.add_argument("--skip-trades",   action="store_true")
    ap.add_argument("--reset-trades",  action="store_true",
                    help="Wipe trades table before import (paper trades only).")
    args = ap.parse_args()

    print("=== ClickHouse migration ===")
    client = get_client()
    print(f"server: {client.server_version}")

    # Sources
    if not os.path.exists(CACHE_PATH):
        print(f"ERROR: cache not found at {CACHE_PATH}")
        sys.exit(1)
    if not os.path.exists(WATCHLIST_PATH):
        print(f"ERROR: watchlist not found at {WATCHLIST_PATH}")
        sys.exit(1)

    print(f"\nLoading {CACHE_PATH}...")
    with open(CACHE_PATH) as f:
        cache = json.load(f)
    print(f"  tokens={len(cache.get('tokens',{}))}  "
          f"info_cache={len(cache.get('info_cache',{}))}")

    print(f"\nLoading {WATCHLIST_PATH}...")
    with open(WATCHLIST_PATH) as f:
        watchlist = json.load(f)

    if args.reset_trades:
        print("\n[reset] truncating paper trades")
        if not args.dry_run:
            client.command("ALTER TABLE trades DELETE WHERE is_paper = 1")

    if not args.skip_tokens:
        print("\n--- tokens ---")
        migrate_tokens(client, cache, args.dry_run)
        migrate_scan_state(client, cache, args.dry_run)

    if not args.skip_watchlist:
        print("\n--- watchlist (dev_scores, kol_weights, pair_scores) ---")
        migrate_watchlist(client, watchlist, args.dry_run)

    if not args.skip_trades:
        print("\n--- trades ---")
        migrate_trades(client, TRADES_CSV, args.dry_run)

    if not args.dry_run:
        print("\n--- final counts ---")
        for tbl in ("tokens", "dev_scores", "kol_weights", "pair_scores",
                    "trades", "scan_state"):
            n = client.query(f"SELECT count() FROM {tbl}").result_rows[0][0]
            print(f"  {tbl:<14} {n}")

    print("\nDone.")


if __name__ == "__main__":
    main()
