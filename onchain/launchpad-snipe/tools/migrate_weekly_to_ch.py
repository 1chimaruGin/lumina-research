"""
migrate_weekly_to_ch.py — One-shot migration of data/weekly/<W>/{kol,dump}_prices.csv
and dev_discovery.csv into ClickHouse `lumina.weekly_tokens` and
`lumina.weekly_dev_discovery`.

Run once. Idempotent — ReplacingMergeTree dedupes on (week, token_addr) and
(week, dev_wallet) using updated_at.

Usage:
    python3 launchpad-snipe/tools/migrate_weekly_to_ch.py
    python3 launchpad-snipe/tools/migrate_weekly_to_ch.py --dry-run
    python3 launchpad-snipe/tools/migrate_weekly_to_ch.py --week 2026-W17
"""
import argparse
import csv
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from db import get_client

BASE = Path("/home/kyi/LuminaV2/onchain/data/weekly")


def f(v):
    """Parse to float-or-None for Nullable columns."""
    try:
        return float(v) if v not in (None, "", "None") else None
    except (ValueError, TypeError):
        return None


def i(v):
    try:
        return int(float(v)) if v not in (None, "", "None") else None
    except (ValueError, TypeError):
        return None


def b(v):
    try:
        return 1 if str(v).strip() in ("1", "true", "True") else 0
    except Exception:
        return 0


def parse_create_time(s: str):
    """'2026-04-19 13:56:12.000 UTC' → datetime."""
    if not s:
        return datetime(1970, 1, 1, tzinfo=timezone.utc)
    try:
        clean = s.replace(" UTC", "").split(".")[0]
        return datetime.strptime(clean, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except Exception:
        return datetime(1970, 1, 1, tzinfo=timezone.utc)


def load_token_rows(week_dir: Path, week: str):
    """Read kol_prices.csv + dump_prices.csv → list of tuples for INSERT."""
    rows = []
    for fname, has_kol in [("kol_prices.csv", 1), ("dump_prices.csv", 0)]:
        p = week_dir / fname
        if not p.exists():
            continue
        with open(p) as fh:
            for r in csv.DictReader(fh):
                tok = (r.get("token_address") or "").lower()
                if not tok:
                    continue
                rows.append((
                    week,
                    tok,
                    i(r.get("create_block")) or 0,
                    parse_create_time(r.get("create_time", "")),
                    r.get("dev_name", "") or "",
                    (r.get("dev_wallet") or "").lower(),
                    has_kol,
                    (r.get("first_kol_name") or None) if has_kol else None,
                    i(r.get("secs_to_kol")),
                    b(r.get("quote_is_bnb")),
                    f(r.get("bnb_price_at_create")),
                    f(r.get("entry_mcap_usd")) or 0.0,
                    f(r.get("peak_mcap_usd")),
                    f(r.get("after_dev_buy_usd")),  # crude proxy for final mcap when missing
                    b(r.get("migrated")),
                    f(r.get("kol_mult")),
                    f(r.get("peak_mult")),
                    f(r.get("mcap_t5s_usd")),
                    f(r.get("mcap_t10s_usd")),
                    f(r.get("mcap_t15s_usd")),
                    f(r.get("mcap_t30s_usd")),
                    f(r.get("mcap_t45s_usd")),
                    f(r.get("mcap_t60s_usd")),
                    f(r.get("mcap_t120s_usd")),
                    i(r.get("uniq_buyers_t5s")),
                    i(r.get("uniq_buyers_t10s")),
                    i(r.get("uniq_buyers_t15s")),
                    i(r.get("uniq_buyers_t30s")),
                    i(r.get("uniq_buyers_t45s")),
                    i(r.get("uniq_buyers_t60s")),
                    i(r.get("uniq_buyers_t120s")),
                    datetime.now(timezone.utc),
                ))
    return rows


def load_discovery_rows(week_dir: Path, week: str):
    """Read dev_discovery.csv → tuples for INSERT."""
    p = week_dir / "dev_discovery.csv"
    if not p.exists():
        return []
    rows = []
    raw_rows = []
    with open(p) as fh:
        for r in csv.DictReader(fh):
            raw_rows.append({
                "wallet": (r.get("dev_wallet") or "").lower(),
                "launches": i(r.get("total_launches")) or 0,
                "kol_hits": i(r.get("kol_hits")) or 0,
                "hit_rate": f(r.get("hit_rate_pct")) or 0.0,
            })
    raw_rows.sort(key=lambda x: -x["hit_rate"])
    for rank, r in enumerate(raw_rows[:30], start=1):
        rows.append((
            week,
            r["wallet"],
            r["wallet"][2:6],  # 4-char alias
            r["launches"],
            r["kol_hits"],
            r["hit_rate"],
            rank,
            datetime.now(timezone.utc),
        ))
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--week", help="ISO week (YYYY-WXX). Default: all.")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    weeks = sorted(d.name for d in BASE.iterdir() if d.is_dir())
    if args.week:
        weeks = [w for w in weeks if w == args.week]
    print(f"Weeks to migrate: {weeks}")

    client = get_client() if not args.dry_run else None

    grand_tokens = 0
    grand_devs = 0
    for week in weeks:
        wdir = BASE / week
        if not wdir.exists():
            print(f"  skip {week}: dir missing")
            continue

        token_rows = load_token_rows(wdir, week)
        dev_rows = load_discovery_rows(wdir, week)
        print(f"  {week}: {len(token_rows)} tokens, {len(dev_rows)} devs")

        if args.dry_run or not token_rows:
            continue

        client.insert("weekly_tokens", token_rows, column_names=[
            "week", "token_addr", "create_block", "create_time",
            "dev_name", "dev_wallet", "has_kol", "first_kol_name",
            "secs_to_kol", "quote_is_bnb", "bnb_price_at_create",
            "entry_mcap_usd", "peak_mcap_usd", "final_mcap_usd",
            "migrated", "kol_mult", "peak_mult",
            "mcap_t5s_usd", "mcap_t10s_usd", "mcap_t15s_usd",
            "mcap_t30s_usd", "mcap_t45s_usd", "mcap_t60s_usd", "mcap_t120s_usd",
            "uniq_buyers_t5s", "uniq_buyers_t10s", "uniq_buyers_t15s",
            "uniq_buyers_t30s", "uniq_buyers_t45s", "uniq_buyers_t60s",
            "uniq_buyers_t120s", "updated_at",
        ])
        grand_tokens += len(token_rows)

        if dev_rows:
            client.insert("weekly_dev_discovery", dev_rows, column_names=[
                "week", "dev_wallet", "dev_name",
                "total_launches", "kol_hits", "hit_rate_pct",
                "rank", "updated_at",
            ])
            grand_devs += len(dev_rows)

    print(f"\nDone. Inserted {grand_tokens} token rows + {grand_devs} dev rows")
    if not args.dry_run:
        n = client.query(
            "SELECT count() FROM lumina.weekly_tokens"
        ).result_rows[0][0]
        d = client.query(
            "SELECT count() FROM lumina.weekly_dev_discovery"
        ).result_rows[0][0]
        print(f"  weekly_tokens total: {n}")
        print(f"  weekly_dev_discovery total: {d}")


if __name__ == "__main__":
    main()
