#!/usr/bin/env python3
"""
The data lake: one DuckDB catalog over the parquet files we already have.

    python lake.py build                 # (re)create the views
    python lake.py tables                # what is in it, with row counts
    python lake.py sql "select ..."      # run a query
    from lake import connect; con = connect()

WHY THIS SHAPE. The parquet files stay the source of truth and nothing is
copied: DuckDB reads them in place, so there is no loading step, no server to
keep alive, and no second copy of 63 GB to keep in sync. Measured on this
machine: a 7-day volume-ratio scan over every Binance symbol takes ~1 s (the
app's own per-symbol loop takes ~3 minutes), 200 trade-days group in 0.2 s, and
a row count over all 442M candles is instant. ClickHouse would need a server,
hours of loading and ~15 GB more disk to beat that on the same queries.

The symbol and venue are not stored inside the kline files -- they are in the
PATH -- so each view extracts them from `filename`. Filters on ts still use
parquet row-group statistics, so a one-symbol slice stays a few milliseconds.
"""

from __future__ import annotations

import sys
from pathlib import Path

import duckdb

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
DB = DATA / "lake.duckdb"
LIVE_DB = HERE / "live" / "live.db"

KL = """select venue, regexp_extract(filename, '{pat}', 1) as symbol,
  ts, open, high, low, close, volume, quote_volume, {extra}
  from read_parquet('{glob}', filename=true)"""


def _kl(venue, glob, pat, extra):
    return f"select '{venue}' as venue, " + KL.format(pat=pat, glob=glob, extra=extra).split("select venue, ", 1)[1]


VIEWS = {
    # ---- 1-minute candles, one view per exchange plus a union ----
    "klines_binance": _kl("binance", str(DATA/"klines/um/*-1m.parquet"), r"klines/um/(.+)-1m\.parquet",
                          "trades, taker_buy_quote"),
    "klines_binance_spot": _kl("binance_spot", str(DATA/"klines/spot/*-1m.parquet"), r"klines/spot/(.+)-1m\.parquet",
                               "trades, taker_buy_quote"),
    "klines_bybit": _kl("bybit", str(DATA/"klines/bybit/*-1m.parquet"), r"klines/bybit/(.+)-1m\.parquet",
                        "null::double as trades, null::double as taker_buy_quote"),
    "klines_okx": _kl("okx", str(DATA/"klines/okx/*-1m.parquet"), r"klines/okx/(.+)-1m\.parquet",
                      "null::double as trades, null::double as taker_buy_quote"),
    "klines_aster": _kl("aster", str(DATA/"klines/aster/*-1m.parquet"), r"klines/aster/(.+)-1m\.parquet",
                        "null::double as trades, null::double as taker_buy_quote"),
    "klines_hyperliquid": _kl("hyperliquid", str(DATA/"klines/hyperliquid/*-1m.parquet"),
                              r"klines/hyperliquid/(.+)-1m\.parquet",
                              "null::double as trades, null::double as taker_buy_quote"),
    # ---- trade level ----
    "aggtrades": f"""select regexp_extract(filename, 'aggtrades/um/([^/]+)/', 1) as symbol,
        regexp_extract(filename, '/(\\d{{4}}-\\d{{2}}-\\d{{2}})\\.parquet', 1) as day,
        transact_time as ts, price, quantity, usd, is_buyer_maker,
        not is_buyer_maker as buyer_aggressive,
        last_trade_id - first_trade_id + 1 as fills
        from read_parquet('{DATA}/aggtrades/um/*/*.parquet', filename=true)""",
    # ---- Binance 5-minute metrics, funding, book depth archive ----
    "metrics": f"""select regexp_extract(filename, 'metrics/um/(.+)-metrics\\.parquet', 1) as symbol, *
        exclude (filename) from read_parquet('{DATA}/metrics/um/*-metrics.parquet', filename=true)""",
    "funding": f"""select regexp_extract(filename, 'funding/um/(.+)-funding\\.parquet', 1) as symbol, *
        exclude (filename) from read_parquet('{DATA}/funding/um/*-funding.parquet', filename=true)""",
    "book_archive": f"""select regexp_extract(filename, 'book/([^/]+)/', 1) as symbol, *
        exclude (filename) from read_parquet('{DATA}/book/*/*.parquet', filename=true)""",
    # ---- live research: written by the paper-trading app ----
    "research_snapshots": f"""select regexp_extract(filename, '/([a-z_]+)_\\d{{6}}\\.parquet', 1) as venue, *
        exclude (filename) from read_parquet('{DATA}/live_research/snapshots/*/*.parquet',
        filename=true, union_by_name=true)""",
    "research_liquidations": f"""select regexp_extract(filename, '/([a-z_]+)_\\d{{6}}\\.parquet', 1) as venue, *
        exclude (filename) from read_parquet('{DATA}/live_research/liquidations/*/*.parquet',
        filename=true, union_by_name=true)""",
    "research_books": f"""select regexp_extract(filename, '/([a-z_]+)_\\d{{6}}\\.parquet', 1) as venue, *
        exclude (filename) from read_parquet('{DATA}/live_research/books/*/*.parquet',
        filename=true, union_by_name=true)""",
    "research_trades": f"""select regexp_extract(filename, '/([a-z_]+)_\\d{{6}}\\.parquet', 1) as venue, *
        exclude (filename) from read_parquet('{DATA}/live_research/trades/*/*.parquet',
        filename=true, union_by_name=true)""",
    # ---- research tables built by the study scripts ----
    "spike_features": f"select * from read_parquet('{DATA}/lake/prespike50.parquet')",
    "spike_features_100x": f"select * from read_parquet('{DATA}/lake/prespike.parquet')",
    "whale_minute": f"select * from read_parquet('{DATA}/lake/whale_minute.parquet')",
}
UNION = ("klines_binance", "klines_bybit", "klines_okx", "klines_aster", "klines_hyperliquid")
CSV_TO_PARQUET = ["prespike50", "prespike", "whale_minute", "confirm", "feat50"]


def connect(read_only=False) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(str(DB), read_only=read_only)
    con.execute("pragma threads=8")
    try:
        con.execute("install sqlite; load sqlite")
        con.execute(f"attach '{LIVE_DB}' as live (type sqlite, read_only)")
    except Exception:                                          # noqa: BLE001
        pass                                                   # app not set up yet
    return con


def build():
    (DATA/"lake").mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(DB))
    con.execute("pragma threads=8")
    for name in CSV_TO_PARQUET:                                 # csv -> parquet, once
        src, dst = HERE/"out"/f"{name}.csv", DATA/"lake"/f"{name}.parquet"
        if src.exists() and (not dst.exists() or src.stat().st_mtime > dst.stat().st_mtime):
            con.execute(f"copy (select * from read_csv_auto('{src}')) to '{dst}' (format parquet)")
            print(f"  {name}.csv -> {dst.name}")
    made = []
    for name, sql in VIEWS.items():
        try:
            con.execute(f"create or replace view {name} as {sql}")
            con.execute(f"select 1 from {name} limit 1")
            made.append(name)
        except Exception as e:                                  # noqa: BLE001
            con.execute(f"drop view if exists {name}")
            print(f"  skipped {name}: {str(e).splitlines()[0][:90]}")
    parts = [f"select * from {v}" for v in UNION if v in made]
    if parts:
        con.execute("create or replace view klines as " + " union all by name ".join(parts))
        made.append("klines")
    con.close()
    print(f"built {len(made)} views in {DB}")
    return made


def tables():
    con = connect()
    rows = []
    for (name,) in con.execute("select view_name from duckdb_views() where internal = false").fetchall():
        try:
            n = con.execute(f"select count(*) from {name}").fetchone()[0]
        except Exception:                                      # noqa: BLE001
            n = None
        rows.append((name, n))
    try:
        for (v, n) in con.execute("select venue, count(*) from live.spikes group by 1").fetchall():
            rows.append((f"live.spikes ({v})", n))
    except Exception:                                          # noqa: BLE001
        pass
    for name, n in sorted(rows):
        print(f"  {name:<28}{'' if n is None else f'{n:>15,} rows'}")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "tables"
    if cmd == "build":
        build()
    elif cmd == "sql":
        con = connect()
        print(con.execute(sys.argv[2]).df().to_string())
    else:
        tables()
