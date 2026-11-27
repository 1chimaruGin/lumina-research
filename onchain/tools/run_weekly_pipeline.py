#!/usr/bin/env python3
"""
run_weekly_pipeline.py — Weekly dev-snipe analysis pipeline.

Flow per week (ISO Mon-Sun):
  Phase 1  Dev Discovery  — Dune: find top devs over rolling 30-day window
  Phase 2  Token Events   — Dune: KOL-hit + no-KOL tokens for those devs in the week
  Phase 3  Price Fetch    — QuickNode: bonding curve mcaps in BNB, net multiples after fees
  Phase 4  Analyze        — Per-dev summary + rolling dev_rankings.csv

Output layout:
  data/weekly/2026-W16/
    dev_discovery.csv       — all devs with hit_rate, launches (30-day rolling)
    kol_token_events.csv    — tokens with KOL buy in week
    no_kol_tokens.csv       — tokens without KOL buy in week
    kol_prices.csv          — bonding curve prices for KOL tokens
    dump_prices.csv         — price movement for no-KOL tokens
    summary.csv             — per-dev aggregated stats
  data/dev_rankings.csv     — rolling history of dev performance across weeks

Usage:
  # Last completed week (default)
  python3 tools/run_weekly_pipeline.py

  # Specific week
  python3 tools/run_weekly_pipeline.py --week 2026-W16

  # Multiple weeks (backtest historical data)
  python3 tools/run_weekly_pipeline.py --week 2026-W13 --week 2026-W14 --week 2026-W15

  # Skip phases you've already run (CSVs present = auto-skip by default)
  python3 tools/run_weekly_pipeline.py --week 2026-W16 --skip-dune --skip-fetch

Options:
  --week         ISO week string(s) e.g. 2026-W16  (default: last completed week)
  --window-days  Discovery window in days           (default: 30)
  --min-launches Min token launches for dev eligibility (default: 50 for 30d, 15 for 7d)
  --min-hit-rate Min KOL hit rate %                 (default: 8.0)
  --skip-dune    Skip Dune queries if CSVs already present
  --skip-fetch   Skip QuickNode price fetch if price CSVs already present
  --rpc          QuickNode RPC URL override
"""

import argparse
import csv
import datetime
import json
import os
import subprocess
import sys
from pathlib import Path

# ── Config ────────────────────────────────────────────────────────────────────

# KOL wallets — stable ground truth (update manually if KOL roster changes)
KOL_WALLETS = [
    ("0xbf004bff64725914ee36d03b87d6965b0ced4903", "A"),
    ("0xfe631cd3c9f7e879f936515265302677805f87b9", "B"),
    ("0x7a2363a401b2340c7941dd2eeff0196a5078d2e6", "C"),
    ("0x2ce9d43d1cba6ae31d7f07bfe0098dfa2d833373", "D"),
    ("0x085111103c78e708199e1779789eefe9529d5d3a", "E"),
    ("0x176e6378b7c9010f0456bee76ce3039d36dc37c8", "F"),
    ("0x7e8fb0392542812476d9f2d0d71c01d1fa0776c5", "G"),
    ("0xa7d4ffc4eca3c71af150ce302560a9d04a1d2b9f", "H"),
    ("0x077b9981bc8a2ca417cea41861111da63266988b", "I"),
    ("0x8d5624fa29526c879a1ca7560961e4c5a08089ae", "J"),
    ("0xa05ec35f7d1eba823cff2ed26aeaed419683742f", "K"),
    ("0x0cfba30f815e6209bb60480236dad04e00e5c7c9", "L"),
    ("0xc2c6acd377458010713e733e1b21dd6f670d091c", "M"),
    ("0x76a280376c5332abbbae1786a73c70116906e757", "N"),
    ("0x38e47fece3ea323e864c65410f6458c820eaa897", "O"),
]

FOUR_MEME_FEE = 0.01  # 1% per side (buy + sell = 2% round-trip)

# ── Env loader ────────────────────────────────────────────────────────────────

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

# ── Date helpers ──────────────────────────────────────────────────────────────

def iso_week_to_range(year: int, week: int):
    """
    Return (start, end) as datetime.date for ISO week (Mon-Sun).
    e.g. 2026-W16 → (2026-04-13, 2026-04-19)
    """
    monday = datetime.date.fromisocalendar(year, week, 1)
    sunday = monday + datetime.timedelta(days=6)
    return monday, sunday

def parse_week(s: str):
    """Parse '2026-W16' → (2026, 16)"""
    parts = s.split("-W")
    if len(parts) != 2:
        raise ValueError(f"Invalid week format: '{s}'. Expected YYYY-WXX e.g. 2026-W16")
    return int(parts[0]), int(parts[1])

def last_completed_week() -> tuple[int, int]:
    """Return the ISO (year, week) of the most recently completed week."""
    today = datetime.date.today()
    # Go back to last Sunday (end of last ISO week)
    days_back = today.isoweekday() % 7  # Mon=1..Sun=7 → Sun=0, Mon=1, ..., Sat=6
    if days_back == 0:
        days_back = 7  # if today is Sunday, last completed week ended yesterday
    last_sat = today - datetime.timedelta(days=days_back)
    iso = last_sat.isocalendar()
    return iso.year, iso.week

def week_dir(base: Path, year: int, week: int) -> Path:
    return base / f"{year}-W{week:02d}"

# ── SQL generators ────────────────────────────────────────────────────────────

def _kol_values_sql() -> str:
    rows = [f"        ({w}, '{n}')" for w, n in KOL_WALLETS]
    return "    SELECT wallet, name FROM (VALUES\n" + ",\n".join(rows) + "\n    ) AS t(wallet, name)"

def _dev_values_sql(devs: list[dict]) -> str:
    """Generate VALUES clause for target_devs CTE from dev_discovery rows."""
    rows = []
    for d in devs:
        wallet = d["dev_wallet"].lower()
        alias  = wallet[2:6]   # short 4-char alias from address
        rows.append(f"        ({wallet}, '{alias}')")
    return "    SELECT wallet, name FROM (VALUES\n" + ",\n".join(rows) + "\n    ) AS t(wallet, name)"

def sql_dev_discovery(start: datetime.date, end: datetime.date,
                      min_launches: int, min_hit_rate: float) -> str:
    kol_vals = _kol_values_sql()
    return f"""
WITH kol_wallets AS (
{kol_vals}
),
window_creates AS (
    SELECT
        c.creator           AS dev_wallet,
        c.token             AS token_address,
        c.evt_block_time    AS create_time
    FROM four_meme_bnb.tokenmanager2_evt_tokencreate c
    WHERE c.evt_block_time >= TIMESTAMP '{start} 00:00:00'
      AND c.evt_block_time <  TIMESTAMP '{end} 00:00:00'
),
dev_launches AS (
    SELECT dev_wallet, COUNT(*) AS total_launches
    FROM window_creates
    GROUP BY dev_wallet
    HAVING COUNT(*) >= {min_launches}
),
kol_hit_tokens AS (
    SELECT DISTINCT wc.dev_wallet, wc.token_address
    FROM window_creates wc
    JOIN four_meme_bnb.tokenmanager2_evt_tokenpurchase p
        ON wc.token_address = p.token
    JOIN kol_wallets k ON p.account = k.wallet
    WHERE DATE_DIFF('second', wc.create_time, p.evt_block_time) BETWEEN 0 AND 300
),
kol_hit_counts AS (
    SELECT dev_wallet, COUNT(*) AS kol_hits
    FROM kol_hit_tokens
    GROUP BY dev_wallet
)
SELECT
    CAST(dl.dev_wallet AS VARCHAR)      AS dev_wallet,
    dl.total_launches,
    COALESCE(kh.kol_hits, 0)           AS kol_hits,
    ROUND(100.0 * COALESCE(kh.kol_hits, 0) / dl.total_launches, 2) AS hit_rate_pct
FROM dev_launches dl
LEFT JOIN kol_hit_counts kh ON dl.dev_wallet = kh.dev_wallet
WHERE COALESCE(kh.kol_hits, 0) * 100.0 / dl.total_launches >= {min_hit_rate}
ORDER BY hit_rate_pct DESC
LIMIT 30
""".strip()


def sql_kol_token_events(devs: list[dict],
                         start: datetime.date, end: datetime.date) -> str:
    kol_vals = _kol_values_sql()
    dev_vals = _dev_values_sql(devs)
    return f"""
WITH kol_wallets AS (
{kol_vals}
),
target_devs AS (
{dev_vals}
),
dev_creates AS (
    SELECT
        c.token             AS token_address,
        d.name              AS dev_name,
        c.creator           AS dev_wallet,
        c.evt_block_time    AS create_time,
        c.evt_block_number  AS create_block
    FROM four_meme_bnb.tokenmanager2_evt_tokencreate c
    JOIN target_devs d ON c.creator = d.wallet
    WHERE c.evt_block_time >= TIMESTAMP '{start} 00:00:00'
      AND c.evt_block_time <  TIMESTAMP '{end} 00:00:00'
),
kol_buys_raw AS (
    SELECT
        p.token             AS token_address,
        k.name              AS kol_name,
        p.evt_block_time    AS kol_buy_time,
        p.evt_block_number  AS kol_buy_block,
        p.evt_tx_hash       AS kol_tx_hash,
        ROW_NUMBER() OVER (
            PARTITION BY p.token
            ORDER BY p.evt_block_time, p.evt_tx_hash
        ) AS rn
    FROM four_meme_bnb.tokenmanager2_evt_tokenpurchase p
    JOIN kol_wallets k ON p.account = k.wallet
    WHERE p.evt_block_time >= TIMESTAMP '{start} 00:00:00'
      AND p.evt_block_time <  TIMESTAMP '{end} 00:00:00'
),
first_kol AS (SELECT * FROM kol_buys_raw WHERE rn = 1),
first_trade_raw AS (
    SELECT
        p.token             AS token_address,
        p.evt_block_time    AS first_trade_time,
        p.evt_block_number  AS first_trade_block,
        p.evt_tx_hash       AS first_trade_tx_hash,
        ROW_NUMBER() OVER (
            PARTITION BY p.token
            ORDER BY p.evt_block_time, p.evt_tx_hash
        ) AS rn
    FROM four_meme_bnb.tokenmanager2_evt_tokenpurchase p
    WHERE p.evt_block_time >= TIMESTAMP '{start} 00:00:00'
      AND p.evt_block_time <  TIMESTAMP '{end} 00:00:00'
),
first_trade AS (SELECT * FROM first_trade_raw WHERE rn = 1)
SELECT
    CAST(dc.token_address   AS VARCHAR)     AS token_address,
    dc.dev_name,
    CAST(dc.dev_wallet      AS VARCHAR)     AS dev_wallet,
    dc.create_time,
    dc.create_block,
    CAST(ft.first_trade_tx_hash AS VARCHAR) AS first_trade_tx_hash,
    ft.first_trade_block,
    DATE_DIFF('second', dc.create_time, ft.first_trade_time) AS secs_to_first_trade,
    fk.kol_name                             AS first_kol_name,
    fk.kol_buy_time,
    fk.kol_buy_block,
    CAST(fk.kol_tx_hash     AS VARCHAR)     AS first_kol_tx_hash,
    DATE_DIFF('second', dc.create_time, fk.kol_buy_time) AS secs_to_kol,
    (fk.kol_buy_block + 100)                AS peak_scan_to_block
FROM dev_creates dc
JOIN first_kol fk ON dc.token_address = fk.token_address
LEFT JOIN first_trade ft ON dc.token_address = ft.token_address
WHERE DATE_DIFF('second', dc.create_time, fk.kol_buy_time) BETWEEN 0 AND 300
ORDER BY dc.create_time DESC
""".strip()


def sql_no_kol_tokens(devs: list[dict],
                      start: datetime.date, end: datetime.date) -> str:
    kol_vals = _kol_values_sql()
    dev_vals = _dev_values_sql(devs)
    return f"""
WITH kol_wallets AS (
{kol_vals}
),
target_devs AS (
{dev_vals}
),
dev_creates AS (
    SELECT
        c.token             AS token_address,
        d.name              AS dev_name,
        c.creator           AS dev_wallet,
        c.evt_block_time    AS create_time,
        c.evt_block_number  AS create_block
    FROM four_meme_bnb.tokenmanager2_evt_tokencreate c
    JOIN target_devs d ON c.creator = d.wallet
    WHERE c.evt_block_time >= TIMESTAMP '{start} 00:00:00'
      AND c.evt_block_time <  TIMESTAMP '{end} 00:00:00'
),
kol_early AS (
    SELECT DISTINCT dc.token_address
    FROM dev_creates dc
    JOIN four_meme_bnb.tokenmanager2_evt_tokenpurchase p
        ON dc.token_address = p.token
    JOIN kol_wallets k ON p.account = k.wallet
    WHERE DATE_DIFF('second', dc.create_time, p.evt_block_time) BETWEEN 0 AND 120
),
had_any_trade AS (
    SELECT DISTINCT dc.token_address, 1 AS traded
    FROM dev_creates dc
    JOIN four_meme_bnb.tokenmanager2_evt_tokenpurchase p
        ON dc.token_address = p.token
    WHERE DATE_DIFF('second', dc.create_time, p.evt_block_time) BETWEEN 0 AND 120
),
first_trade_raw AS (
    SELECT
        p.token             AS token_address,
        p.evt_block_time    AS first_trade_time,
        p.evt_block_number  AS first_trade_block,
        p.evt_tx_hash       AS first_trade_tx_hash,
        ROW_NUMBER() OVER (
            PARTITION BY p.token
            ORDER BY p.evt_block_time, p.evt_tx_hash
        ) AS rn
    FROM four_meme_bnb.tokenmanager2_evt_tokenpurchase p
    WHERE p.evt_block_time >= TIMESTAMP '{start} 00:00:00'
      AND p.evt_block_time <  TIMESTAMP '{end} 00:00:00'
),
first_trade AS (SELECT * FROM first_trade_raw WHERE rn = 1)
SELECT
    CAST(dc.token_address       AS VARCHAR)     AS token_address,
    dc.dev_name,
    CAST(dc.dev_wallet          AS VARCHAR)     AS dev_wallet,
    dc.create_time,
    dc.create_block,
    COALESCE(hat.traded, 0)                     AS had_any_trade_120s,
    CAST(ft.first_trade_tx_hash AS VARCHAR)     AS first_trade_tx_hash,
    ft.first_trade_block,
    (dc.create_block + 40)                      AS dump_scan_to_block
FROM dev_creates dc
LEFT JOIN kol_early   ke  ON dc.token_address = ke.token_address
LEFT JOIN had_any_trade hat ON dc.token_address = hat.token_address
LEFT JOIN first_trade  ft  ON dc.token_address = ft.token_address
WHERE ke.token_address IS NULL
ORDER BY dc.create_time DESC
""".strip()

# ── CSV helpers ───────────────────────────────────────────────────────────────

def read_csv(path: str) -> list[dict]:
    with open(path, newline="") as f:
        return list(csv.DictReader(f))

def write_csv(path: str, rows: list[dict]):
    if not rows:
        open(path, "w").close()
        return
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

# ── Analysis ──────────────────────────────────────────────────────────────────

def _safe_float(v, default=None):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default

def analyze_week(out_dir: Path, year: int, week: int,
                 discovery_rows: list[dict]) -> list[dict]:
    """
    Compute per-dev summary stats from kol_prices.csv + dump_prices.csv.
    Returns list of summary rows (one per dev).
    """
    kol_path  = out_dir / "kol_prices.csv"
    dump_path = out_dir / "dump_prices.csv"

    kol_rows  = read_csv(str(kol_path))  if kol_path.exists()  else []
    dump_rows = read_csv(str(dump_path)) if dump_path.exists() else []

    # Map dev_wallet → hit_rate from discovery
    disc_map = {r["dev_wallet"].lower(): r for r in discovery_rows}

    # Group by dev_name
    devs = sorted(set(r["dev_name"] for r in kol_rows + dump_rows))

    summary = []
    for dev in devs:
        kol_dev  = [r for r in kol_rows  if r["dev_name"] == dev]
        dump_dev = [r for r in dump_rows if r["dev_name"] == dev]

        # KOL-hit tokens stats
        peak_mults = [_safe_float(r.get("peak_mult"))     for r in kol_dev]
        peak_mults = [x for x in peak_mults if x is not None and x > 0]
        net_mults  = [m * (1 - FOUR_MEME_FEE)**2 for m in peak_mults]

        # No-KOL token dump stats
        final_drops = [_safe_float(r.get("final_drop_pct")) for r in dump_dev]
        final_drops = [x for x in final_drops if x is not None]
        # Net final P&L% after round-trip fee: position worth (1-drop%/100) × entry at exit
        # Net proceeds = (1-drop/100) × 0.99^2 (buy fee + sell fee)
        net_final_pnls = [(1 - d/100) * (1 - FOUR_MEME_FEE)**2 * 100 - 100
                          for d in final_drops]

        n_kol  = len(kol_dev)
        n_dump = len(dump_dev)
        total  = n_kol + n_dump
        weekly_hit_rate = round(100 * n_kol / total, 2) if total > 0 else 0.0

        # Discovery hit rate (30d rolling)
        dev_wallet = kol_dev[0]["dev_wallet"].lower() if kol_dev else (
                     dump_dev[0]["dev_wallet"].lower() if dump_dev else "")
        disc = disc_map.get(dev_wallet, {})
        disc_hit_rate = _safe_float(disc.get("hit_rate_pct"))

        def pct(arr, fn):
            n = len(arr)
            return round(100 * sum(1 for x in arr if fn(x)) / n, 1) if n else 0.0

        def med(arr):
            if not arr:
                return ""
            s = sorted(arr)
            return round(s[len(s)//2], 4)

        row = {
            "week":              f"{year}-W{week:02d}",
            "dev_name":          dev,
            "dev_wallet":        dev_wallet,
            # Discovery window (30d rolling)
            "disc_30d_hit_rate": disc_hit_rate if disc_hit_rate is not None else "",
            "disc_30d_launches": disc.get("total_launches", ""),
            # This week's counts
            "week_total_tokens": total,
            "week_kol_hits":     n_kol,
            "week_hit_rate_pct": weekly_hit_rate,
            # Peak mult (gross BNB mcap ratio)
            "peak_mult_median":  med(peak_mults),
            "peak_mult_p75":     round(sorted(peak_mults)[int(len(peak_mults)*0.75)], 4) if peak_mults else "",
            "peak_mult_p90":     round(sorted(peak_mults)[int(len(peak_mults)*0.90)], 4) if peak_mults else "",
            "pct_reach_2x":      pct(peak_mults, lambda x: x >= 2.0),
            "pct_reach_3x":      pct(peak_mults, lambda x: x >= 3.0),
            # Net mult after 1%+1% round-trip fee
            "net_peak_mult_med": med(net_mults),
            # Dead-trade (no-KOL) cost
            "dead_median_final_drop_pct":  med(final_drops),
            "dead_net_pnl_pct_median":     med(net_final_pnls),
            "dead_pct_dump_gt15":          pct(final_drops, lambda x: x > 15),
            "dead_pct_pump":               pct(final_drops, lambda x: x < 0),
        }
        summary.append(row)

    return summary

def update_rankings(rankings_path: Path, new_rows: list[dict]):
    """Append new summary rows to rolling dev_rankings.csv."""
    existing = []
    if rankings_path.exists():
        existing = read_csv(str(rankings_path))
        # Remove rows for the same weeks we're about to write (avoid duplicates)
        new_weeks = {r["week"] for r in new_rows}
        existing = [r for r in existing if r["week"] not in new_weeks]

    all_rows = existing + new_rows
    if all_rows:
        write_csv(str(rankings_path), all_rows)
        print(f"  dev_rankings.csv updated ({len(all_rows)} total rows)")

# ── Pipeline phases ───────────────────────────────────────────────────────────

def phase1_dev_discovery(dune, out_dir: Path, year: int, week: int,
                         window_days: int, min_launches: int,
                         min_hit_rate: float, skip: bool) -> list[dict]:
    path = out_dir / "dev_discovery.csv"
    if skip and path.exists():
        rows = read_csv(str(path))
        print(f"  [skip] dev_discovery.csv already present ({len(rows)} devs)")
        return rows

    # 30-day window ending at end of the week
    _, week_end = iso_week_to_range(year, week)
    disc_start = week_end - datetime.timedelta(days=window_days)

    print(f"\n[Phase 1] Dev Discovery — {disc_start} → {week_end} "
          f"(min_launches={min_launches}, min_hit_rate={min_hit_rate}%)")

    sql = sql_dev_discovery(disc_start, week_end + datetime.timedelta(days=1),
                            min_launches, min_hit_rate)
    rows = dune.run_sql(sql, "dev_discovery")
    dune.rows_to_csv(rows, str(path))
    return rows


def phase2_token_events(dune, out_dir: Path, devs: list[dict],
                        year: int, week: int, skip: bool):
    kol_path  = out_dir / "kol_token_events.csv"
    nokol_path = out_dir / "no_kol_tokens.csv"

    week_start, week_end = iso_week_to_range(year, week)
    # +1 day so end is exclusive
    end_excl = week_end + datetime.timedelta(days=1)

    if skip and kol_path.exists() and nokol_path.exists():
        kol   = read_csv(str(kol_path))
        nokol = read_csv(str(nokol_path))
        print(f"  [skip] Token event CSVs present "
              f"(kol={len(kol)}, no_kol={len(nokol)})")
        return

    print(f"\n[Phase 2] Token Events — {week_start} → {week_end} "
          f"({len(devs)} devs)")

    if not devs:
        print("  WARNING: No devs discovered — skipping token events")
        return

    print(f"  Running kol_token_events...")
    kol_rows = dune.run_sql(
        sql_kol_token_events(devs, week_start, end_excl),
        "kol_token_events"
    )
    dune.rows_to_csv(kol_rows, str(kol_path))

    print(f"  Running no_kol_tokens...")
    nokol_rows = dune.run_sql(
        sql_no_kol_tokens(devs, week_start, end_excl),
        "no_kol_tokens"
    )
    dune.rows_to_csv(nokol_rows, str(nokol_path))


def phase3_price_fetch(out_dir: Path, rpc_url: str, skip: bool, workers: int = 6):
    kol_in    = out_dir / "kol_token_events.csv"
    nokol_in  = out_dir / "no_kol_tokens.csv"
    kol_out   = out_dir / "kol_prices.csv"
    dump_out  = out_dir / "dump_prices.csv"

    fetcher = Path(__file__).parent / "fetch_prices.py"

    def run_fetch(mode, inp, outp):
        if skip and outp.exists():
            rows = read_csv(str(outp))
            print(f"  [skip] {outp.name} already present ({len(rows)} rows)")
            return
        if not inp.exists():
            print(f"  SKIP {mode}: {inp.name} not found")
            return
        print(f"  Running {mode} price fetch ({inp.name})...")
        cmd = [
            sys.executable, str(fetcher),
            "--mode", mode,
            "--input", str(inp),
            "--output", str(outp),
            "--rpc", rpc_url,
            "--workers", str(workers),
        ]
        result = subprocess.run(cmd, capture_output=False)
        if result.returncode != 0:
            print(f"  ERROR: price fetch {mode} failed (exit {result.returncode})")

    print(f"\n[Phase 3] Price Fetch")
    run_fetch("kol",  kol_in,   kol_out)
    run_fetch("dump", nokol_in, dump_out)


def phase4_analyze(out_dir: Path, year: int, week: int,
                   discovery_rows: list[dict], rankings_path: Path):
    print(f"\n[Phase 4] Analysis")
    summary = analyze_week(out_dir, year, week, discovery_rows)
    if not summary:
        print("  No data to analyze")
        return

    write_csv(str(out_dir / "summary.csv"), summary)
    print(f"  summary.csv written ({len(summary)} devs)")
    update_rankings(rankings_path, summary)

    # Print table
    print(f"\n{'='*80}")
    print(f"WEEK {year}-W{week:02d} — Dev Performance Summary")
    print(f"{'='*80}")
    hdr = (f"  {'Dev':<6} {'30d%':>6} {'Wk%':>6} {'N':>4} "
           f"{'MedX':>7} {'NetX':>7} {'≥2x':>6} {'≥3x':>6} "
           f"{'DdMed':>7} {'DdNet':>8} {'Pump%':>7}")
    print(hdr)
    print(f"  {'-'*78}")
    for r in sorted(summary, key=lambda x: -(float(x["week_hit_rate_pct"] or 0))):
        disc  = r['disc_30d_hit_rate']
        disc_s = f"{float(disc):.1f}%" if disc != "" else "  —  "
        wk    = f"{float(r['week_hit_rate_pct']):.1f}%"
        med   = r['peak_mult_median']
        net   = r['net_peak_mult_med']
        p2    = r['pct_reach_2x']
        p3    = r['pct_reach_3x']
        ddmed = r['dead_median_final_drop_pct']
        ddnet = r['dead_net_pnl_pct_median']
        pump  = r['dead_pct_pump']
        print(f"  {r['dev_name']:<6} {disc_s:>6} {wk:>6} "
              f"{r['week_kol_hits']:>4}/{r['week_total_tokens']:<3} "
              f"{med:>7} {net:>7} {p2:>5}% {p3:>5}% "
              f"{ddmed:>6}% {ddnet:>7}% {pump:>6}%")

# ── Entry point ───────────────────────────────────────────────────────────────

def main():
    p = argparse.ArgumentParser(
        description="Weekly dev-snipe analysis pipeline",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--week", action="append", dest="weeks",
                   help="ISO week e.g. 2026-W16 (repeatable). Default: last completed week")
    p.add_argument("--window-days",  type=int,   default=30,
                   help="Rolling discovery window in days (default: 30)")
    p.add_argument("--min-launches", type=int,   default=0,
                   help="Min launches for dev eligibility (0 = auto: 50 for 30d, 15 for 7d)")
    p.add_argument("--min-hit-rate", type=float, default=8.0,
                   help="Min KOL hit rate %% for dev eligibility (default: 8.0)")
    p.add_argument("--skip-dune",    action="store_true",
                   help="Skip Dune queries if output CSVs already exist")
    p.add_argument("--skip-fetch",   action="store_true",
                   help="Skip QuickNode price fetch if price CSVs already exist")
    p.add_argument("--rpc",          help="QuickNode RPC URL override")
    p.add_argument("--workers",      type=int, default=6,
                   help="Concurrent RPC workers for price fetch (default 6)")
    args = p.parse_args()

    env = load_env()
    dune_key = env.get("DUNE_API_KEY", "")
    if not dune_key:
        print("ERROR: DUNE_API_KEY not found in .env")
        sys.exit(1)

    rpc_url = args.rpc or env.get("QUICKNODE_BSC_RPC_URL", "")
    if not rpc_url:
        print("ERROR: QUICKNODE_BSC_RPC_URL not found in .env")
        sys.exit(1)

    # Determine weeks to process
    if args.weeks:
        weeks = [parse_week(w) for w in args.weeks]
    else:
        weeks = [last_completed_week()]

    min_launches = args.min_launches
    if min_launches == 0:
        min_launches = 50 if args.window_days >= 21 else 15

    base_dir      = Path(__file__).parent.parent / "data" / "weekly"
    rankings_path = Path(__file__).parent.parent / "data" / "dev_rankings.csv"
    base_dir.mkdir(parents=True, exist_ok=True)

    sys.path.insert(0, str(Path(__file__).parent))
    from dune_api import DuneClient
    dune = DuneClient(dune_key)

    for year, week in weeks:
        ws, we = iso_week_to_range(year, week)
        print(f"\n{'#'*60}")
        print(f"# Processing {year}-W{week:02d}  ({ws} → {we})")
        print(f"{'#'*60}")

        out_dir = week_dir(base_dir, year, week)
        out_dir.mkdir(parents=True, exist_ok=True)

        disc_rows  = phase1_dev_discovery(
            dune, out_dir, year, week,
            window_days=args.window_days,
            min_launches=min_launches,
            min_hit_rate=args.min_hit_rate,
            skip=args.skip_dune,
        )

        phase2_token_events(dune, out_dir, disc_rows, year, week, skip=args.skip_dune)
        phase3_price_fetch(out_dir, rpc_url, skip=args.skip_fetch, workers=args.workers)
        phase4_analyze(out_dir, year, week, disc_rows, rankings_path)

    print(f"\nDone. Data in data/weekly/")


if __name__ == "__main__":
    main()
