"""
weekly_retrain.py — Compute the weekly top-30 dev discovery list from
ClickHouse `lumina.tokens` and write to `lumina.weekly_dev_discovery`.

This replaces the Dune-based `tools/run_weekly_pipeline.py` Phase 1
(dev_discovery). It uses on-chain data we already have in ClickHouse
(populated by daily_retrain.py) so it's free, fast, and Dune-independent.

Algorithm: for the requested ISO week W,
  1. Window = [end_of_W - 30 days, end_of_W).
  2. Group `lumina.tokens` by dev_wallet over that window.
  3. Filter: total_launches >= 50 AND hit_rate_pct >= 8.0.
  4. Take top-30 by hit_rate, ranked.
  5. Upsert into `weekly_dev_discovery` with week=W.

Usage:
    python3 launchpad-snipe/tools/weekly_retrain.py
    python3 launchpad-snipe/tools/weekly_retrain.py --week 2026-W18
"""
import argparse
import datetime
import os
import sys
from datetime import datetime as dt, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from db import get_client


def parse_week(s: str) -> tuple[int, int]:
    parts = s.split("-W")
    if len(parts) != 2:
        raise ValueError(f"Bad week format '{s}', expected YYYY-WXX")
    return int(parts[0]), int(parts[1])


def iso_week_end(year: int, week: int) -> datetime.date:
    """Last calendar day (Sunday) of an ISO week."""
    return datetime.date.fromisocalendar(year, week, 7)


def current_iso_week() -> str:
    today = datetime.date.today()
    iso = today.isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--week", default=None,
                    help="ISO week (YYYY-WXX). Default: current week.")
    ap.add_argument("--min-launches", type=int, default=50)
    ap.add_argument("--min-hit-rate", type=float, default=8.0)
    ap.add_argument("--top-n", type=int, default=30)
    ap.add_argument("--window-days", type=int, default=30)
    args = ap.parse_args()

    week = args.week or current_iso_week()
    year, wk = parse_week(week)
    end_date = iso_week_end(year, wk) + datetime.timedelta(days=1)
    start_date = end_date - datetime.timedelta(days=args.window_days)
    end_ts   = int(dt(end_date.year, end_date.month, end_date.day,
                      tzinfo=timezone.utc).timestamp())
    start_ts = int(dt(start_date.year, start_date.month, start_date.day,
                      tzinfo=timezone.utc).timestamp())

    print(f"=== weekly_retrain {week} ===")
    print(f"  window: {start_date} → {end_date}  ({args.window_days} days)")

    client = get_client()

    # 1. Compute top-N devs from `tokens`
    rows = client.query(f"""
        SELECT
            any(dev_wallet) AS dev_wallet,
            dev_name,
            count() AS total_launches,
            countIf(has_kol = 1) AS kol_hits,
            round(100.0 * countIf(has_kol = 1) / count(), 2) AS hit_rate_pct
        FROM tokens
        WHERE toUnixTimestamp(create_ts) >= {start_ts}
          AND toUnixTimestamp(create_ts) <  {end_ts}
        GROUP BY dev_name
        HAVING total_launches >= {args.min_launches}
           AND hit_rate_pct  >= {args.min_hit_rate}
        ORDER BY hit_rate_pct DESC, total_launches DESC
        LIMIT {args.top_n}
    """).result_rows

    if not rows:
        print(f"  WARN: 0 devs matched filter for {week} — nothing to write.")
        return

    print(f"  found {len(rows)} eligible devs:")
    print(f"  {'rank':<5} {'dev':<6} {'launches':>9} {'kol_hits':>9} {'hit_rate':>9}")
    for rank, r in enumerate(rows, start=1):
        print(f"  {rank:<5} {r[1]:<6} {r[2]:>9} {r[3]:>9} {r[4]:>8.2f}%")

    # 2. Insert into weekly_dev_discovery
    now = dt.now(timezone.utc)
    insert_rows = [
        (week, r[0], r[1], int(r[2]), int(r[3]), float(r[4]), rank, now)
        for rank, r in enumerate(rows, start=1)
    ]
    client.insert("weekly_dev_discovery", insert_rows, column_names=[
        "week", "dev_wallet", "dev_name", "total_launches",
        "kol_hits", "hit_rate_pct", "rank", "updated_at",
    ])
    print(f"\n  ✓ {len(insert_rows)} rows written to weekly_dev_discovery for {week}")

    # Verify: query latest view
    n_latest = client.query(
        "SELECT count() FROM dev_discovery_latest"
    ).result_rows[0][0]
    print(f"  dev_discovery_latest now returns {n_latest} rows")


if __name__ == "__main__":
    main()
