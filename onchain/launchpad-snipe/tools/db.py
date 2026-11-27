"""
db.py — Thin ClickHouse client wrapper for launchpad-snipe Python tools.

Uses clickhouse-connect over HTTP (port 8123). The C++ sniper uses libcurl
to talk to the same endpoint.

Usage:
    from db import get_client
    client = get_client()
    client.query("SELECT count() FROM lumina.tokens").result_rows
    client.insert("tokens", rows, column_names=[...])
"""
import os
from typing import Optional

import clickhouse_connect

DEFAULT_HOST     = "127.0.0.1"
DEFAULT_HTTP_PORT = 8123
DEFAULT_DB       = "lumina"


def get_client(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_HTTP_PORT,
    database: str = DEFAULT_DB,
) -> clickhouse_connect.driver.Client:
    """Return a connected ClickHouse client.

    Honors env overrides:
      CLICKHOUSE_HOST, CLICKHOUSE_PORT, CLICKHOUSE_DB
    """
    host = os.environ.get("CLICKHOUSE_HOST", host)
    port = int(os.environ.get("CLICKHOUSE_PORT", port))
    database = os.environ.get("CLICKHOUSE_DB", database)
    return clickhouse_connect.get_client(
        host=host,
        port=port,
        database=database,
        compress=False,            # local box; compression overhead > savings
        settings={"async_insert": 0},
    )


def ping(client=None) -> bool:
    """True if ClickHouse responds. Prints diagnostic on failure."""
    try:
        c = client or get_client()
        c.query("SELECT 1")
        return True
    except Exception as e:
        print(f"[db] ping failed: {e}")
        return False


if __name__ == "__main__":
    # Smoke test
    c = get_client()
    print("ClickHouse:", c.server_version)
    rows = c.query("SHOW TABLES").result_rows
    print(f"Tables in {DEFAULT_DB}: {[r[0] for r in rows]}")
    n = c.query("SELECT count() FROM lumina.tokens").result_rows[0][0]
    print(f"tokens rows: {n}")
