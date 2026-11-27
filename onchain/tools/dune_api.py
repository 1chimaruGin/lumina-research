#!/usr/bin/env python3
"""
dune_api.py — Dune Analytics API v1 client.

Strategy: reuse 3 persistent query slots (dev_discovery, kol_token_events, no_kol_tokens).
  - First run: creates the 3 queries, saves their IDs to .dune_query_ids.json
  - Every subsequent run: updates the SQL in-place via PATCH, then executes
  - This avoids the free-plan limit on private query count.

Free-plan notes:
  - DELETE /query/{id}: not supported (returns 405) — we never delete
  - is_private=False: public queries, no private-slot limit
  - Query creation is limited, so we minimise creates to 3 total per lifetime
"""

import json
import os
import time
import urllib.request
import urllib.error

DUNE_BASE    = "https://api.dune.com/api/v1"
IDS_FILE     = os.path.join(os.path.dirname(__file__), ".dune_query_ids.json")


class DuneError(Exception):
    pass


class DuneClient:
    def __init__(self, api_key: str):
        self.api_key = api_key
        self._ids: dict[str, int] = self._load_ids()

    # ── ID persistence ────────────────────────────────────────────────────────

    def _load_ids(self) -> dict[str, int]:
        if os.path.exists(IDS_FILE):
            with open(IDS_FILE) as f:
                return json.load(f)
        return {}

    def _save_ids(self):
        with open(IDS_FILE, "w") as f:
            json.dump(self._ids, f, indent=2)

    # ── HTTP ──────────────────────────────────────────────────────────────────

    def _request(self, method: str, path: str, body: dict = None,
                 retries: int = 5) -> dict:
        import requests
        url = f"{DUNE_BASE}{path}"
        headers = {
            "X-DUNE-API-KEY": self.api_key,
            "Content-Type":   "application/json",
        }
        for attempt in range(retries):
            try:
                resp = requests.request(
                    method, url,
                    headers=headers,
                    json=body if body is not None else None,
                    timeout=120,
                    stream=True,
                )
                if not resp.ok:
                    raise DuneError(f"HTTP {resp.status_code} {method} {path}: {resp.text[:300]}")
                return resp.json()
            except DuneError:
                raise
            except Exception as e:
                if attempt < retries - 1:
                    wait = 5 * (attempt + 1)
                    print(f"    Dune: network error ({e.__class__.__name__}), retry {attempt+1}/{retries-1} in {wait}s...", flush=True)
                    time.sleep(wait)
                else:
                    raise DuneError(f"Network error after {retries} attempts: {e}") from e
        raise DuneError("unreachable")

    # ── Query management ──────────────────────────────────────────────────────

    def _create_query(self, sql: str, slot: str) -> int:
        """Create a new public query. Returns query_id. Only called once per slot."""
        result = self._request("POST", "/query", {
            "name":       f"lumina_pipeline_{slot}",
            "query_sql":  sql,
            "is_private": False,
            "parameters": [],
        })
        qid = result.get("query_id")
        if qid is None:
            raise DuneError(f"create_query got no query_id: {result}")
        self._ids[slot] = qid
        self._save_ids()
        print(f"  Dune: created slot '{slot}' → query_id={qid} (saved)", flush=True)
        return qid

    def _update_query(self, query_id: int, sql: str, slot: str):
        """Update SQL in an existing query via PATCH."""
        self._request("PATCH", f"/query/{query_id}", {"query_sql": sql})
        print(f"  Dune: updated slot '{slot}' (query_id={query_id})", flush=True)

    def _get_or_create(self, sql: str, slot: str) -> int:
        """
        Return query_id for slot. Creates the query if it doesn't exist yet,
        otherwise updates the SQL in the existing query.
        """
        if slot in self._ids:
            qid = self._ids[slot]
            self._update_query(qid, sql, slot)
            return qid
        return self._create_query(sql, slot)

    # ── Execution ─────────────────────────────────────────────────────────────

    def _execute(self, query_id: int) -> str:
        """Start executing a query. Returns execution_id."""
        result = self._request("POST", f"/query/{query_id}/execute", None)
        eid = result.get("execution_id")
        if not eid:
            raise DuneError(f"execute got no execution_id: {result}")
        return eid

    def _poll(self, execution_id: str, timeout_s: int = 600,
              page_size: int = 3000) -> list[dict]:
        """Poll until done, then paginate results. Returns full row list."""
        deadline = time.time() + timeout_s
        terminal = {"QUERY_STATE_COMPLETED", "QUERY_STATE_FAILED",
                    "QUERY_STATE_CANCELLED", "QUERY_STATE_EXPIRED"}
        while time.time() < deadline:
            r     = self._request("GET", f"/execution/{execution_id}/status")
            state = r.get("state", "UNKNOWN")
            if state in terminal:
                if state != "QUERY_STATE_COMPLETED":
                    raise DuneError(f"Query ended: {state}")
                # Paginate results to avoid IncompleteRead on large responses
                all_rows: list[dict] = []
                offset = 0
                while True:
                    result = self._request(
                        "GET",
                        f"/execution/{execution_id}/results"
                        f"?limit={page_size}&offset={offset}"
                    )
                    page = result.get("result", {}).get("rows", [])
                    all_rows.extend(page)
                    if len(page) < page_size:
                        break
                    offset += page_size
                    print(f"    Dune: fetched {len(all_rows)} rows so far...", flush=True)
                return all_rows
            print(f"    Dune: {state} — waiting 5s...", flush=True)
            time.sleep(5)
        raise DuneError(f"Timed out after {timeout_s}s for {execution_id}")

    # ── Primary entry point ───────────────────────────────────────────────────

    def run_sql(self, sql: str, slot: str, timeout_s: int = 600) -> list[dict]:
        """
        Run SQL using a persistent named slot (3 slots reused across all weeks).
        slot: one of 'dev_discovery' | 'kol_token_events' | 'no_kol_tokens'
        """
        query_id = self._get_or_create(sql, slot)
        print(f"  Dune: executing slot '{slot}' (query_id={query_id})...", flush=True)
        eid  = self._execute(query_id)
        print(f"  Dune: execution_id={eid}", flush=True)
        rows = self._poll(eid, timeout_s=timeout_s)
        print(f"  Dune: ✓ {len(rows)} rows", flush=True)
        return rows

    # ── CSV helper ────────────────────────────────────────────────────────────

    @staticmethod
    def rows_to_csv(rows: list[dict], path: str):
        import csv
        if not rows:
            print(f"  Warning: 0 rows → {path}")
            open(path, "w").close()
            return
        with open(path, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)
        print(f"  Wrote {len(rows)} rows → {path}")
