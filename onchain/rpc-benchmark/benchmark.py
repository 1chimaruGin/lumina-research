#!/usr/bin/env python3
"""
BSC RPC Provider Benchmark
===========================
Measures what actually matters for front-running:

  Test 1 — HTTP latency     : eth_blockNumber x20 → p50 / p90 / p99
  Test 2 — WSS block speed  : newHeads — who sees each new block first?
  Test 3 — WSS mempool speed: newPendingTransactions — who sees each tx first?

Run for ~60s then Ctrl+C. Results printed as a markdown table.

Usage:
  pip install websockets aiohttp
  python3 benchmark.py [--duration 60] [--env .env]
"""

import asyncio
import time
import json
import statistics
import argparse
import os
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Optional

try:
    import aiohttp
    import websockets
except ImportError:
    print("Missing deps. Run: pip install websockets aiohttp")
    sys.exit(1)

# ── Config ────────────────────────────────────────────────────────────────────

def load_env(path: str) -> dict:
    env = {}
    if not os.path.exists(path):
        return env
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith('#'): continue
            if '=' not in line: continue
            k, v = line.split('=', 1)
            if v and not v.startswith('#'):
                env[k.strip()] = v.strip()
    return env

def build_providers(env: dict) -> list[dict]:
    candidates = [
        ("QuickNode",   env.get("QUICKNODE_BSC_HTTPS"),   env.get("QUICKNODE_BSC_WSS")),
        ("Chainstack",  env.get("CHAINSTACK_BSC_HTTPS"),  env.get("CHAINSTACK_BSC_WSS")),
        ("NodeReal",    env.get("NODEREAL_BSC_HTTPS"),     env.get("NODEREAL_BSC_WSS")),
        ("Alchemy",     env.get("ALCHEMY_BSC_HTTPS"),      env.get("ALCHEMY_BSC_WSS")),
        ("GetBlock",    env.get("GETBLOCK_BSC_HTTPS"),     env.get("GETBLOCK_BSC_WSS")),
    ]
    providers = []
    for name, https, wss in candidates:
        if https and wss:
            providers.append({"name": name, "https": https, "wss": wss})
    return providers

# ── Shared results store ──────────────────────────────────────────────────────

@dataclass
class ProviderResults:
    name: str
    # HTTP
    http_latencies_ms: list = field(default_factory=list)
    # WSS blocks: block_hash → receive_time_ns
    block_times: dict = field(default_factory=dict)
    # WSS pending: tx_hash → receive_time_ns
    tx_times: dict = field(default_factory=dict)
    # errors
    errors: int = 0

# ── Test 1: HTTP Latency ──────────────────────────────────────────────────────

async def test_http(provider: dict, results: ProviderResults, n: int = 30):
    payload = json.dumps({"jsonrpc":"2.0","method":"eth_blockNumber","params":[],"id":1})
    headers = {"Content-Type": "application/json"}
    try:
        async with aiohttp.ClientSession() as session:
            for _ in range(n):
                t0 = time.perf_counter()
                async with session.post(provider["https"], data=payload, headers=headers, timeout=aiohttp.ClientTimeout(total=5)) as resp:
                    await resp.json(content_type=None)
                results.http_latencies_ms.append((time.perf_counter() - t0) * 1000)
                await asyncio.sleep(0.1)
    except Exception as e:
        results.errors += 1
        print(f"[{provider['name']}] HTTP error: {e}")

# ── Test 2 + 3: WSS Block + Mempool Speed ────────────────────────────────────

# Shared dicts across all providers — keyed by hash → dict[provider → time_ns]
g_block_first: dict[str, dict[str, int]] = defaultdict(dict)
g_tx_first:    dict[str, dict[str, int]] = defaultdict(dict)
g_lock = asyncio.Lock()

async def wss_listener(provider: dict, results: ProviderResults,
                       stop_event: asyncio.Event):
    name = provider["name"]
    wss_url = provider["wss"]

    # Hash-only pending txs (no `true` flag) — far less data, works on free tiers.
    # Enough for latency comparison: we just need to see who gets each hash first.
    sub_blocks  = json.dumps({"jsonrpc":"2.0","id":1,"method":"eth_subscribe","params":["newHeads"]})
    sub_pending = json.dumps({"jsonrpc":"2.0","id":2,"method":"eth_subscribe","params":["newPendingTransactions"]})

    backoff = 2.0
    while not stop_event.is_set():
        try:
            async with websockets.connect(
                wss_url,
                ping_interval=20,
                ping_timeout=10,
                open_timeout=10,
                max_size=2**22,
                additional_headers={"User-Agent": "bsc-benchmark/1.0"},
            ) as ws:
                await ws.send(sub_blocks)
                await ws.send(sub_pending)
                print(f"[{name}] WSS connected")
                backoff = 2.0  # reset on successful connect

                async for raw in ws:
                    if stop_event.is_set():
                        break
                    recv_ns = time.time_ns()
                    try:
                        msg = json.loads(raw)
                    except Exception:
                        continue

                    if msg.get("method") != "eth_subscription":
                        continue
                    result = msg.get("params", {}).get("result", {})

                    # newHeads → result is object with "hash"
                    if isinstance(result, dict) and "hash" in result:
                        block_hash = result["hash"].lower()
                        async with g_lock:
                            g_block_first[block_hash][name] = recv_ns
                        results.block_times[block_hash] = recv_ns

                    # newPendingTransactions (hash-only) → result is a string
                    elif isinstance(result, str) and result.startswith("0x"):
                        tx_hash = result.lower()
                        async with g_lock:
                            g_tx_first[tx_hash][name] = recv_ns
                        results.tx_times[tx_hash] = recv_ns

        except asyncio.CancelledError:
            break
        except Exception as e:
            if not stop_event.is_set():
                results.errors += 1
                print(f"[{name}] WSS error: {e} — reconnecting in {backoff:.0f}s")
                # Interruptible sleep — exits immediately when stop_event fires
                try:
                    await asyncio.wait_for(
                        asyncio.shield(stop_event.wait()), timeout=backoff
                    )
                except asyncio.TimeoutError:
                    pass
                backoff = min(backoff * 2, 30.0)

# ── Results Analysis ──────────────────────────────────────────────────────────

def pct(data, p):
    if not data: return float('nan')
    return statistics.quantiles(sorted(data), n=100)[p - 1]

def analyse_race(race_dict: dict, provider_names: list[str], label: str):
    """
    For each observed hash: rank all providers by receive time.
    Count how often each provider is #1 (fastest).
    Compute median lead/lag vs the fastest provider (in ms).
    """
    wins = defaultdict(int)
    leads_ms: dict[str, list[float]] = defaultdict(list)
    total = 0

    for hash_, times in race_dict.items():
        if len(times) < 2:
            continue  # only one provider saw it — not comparable
        total += 1
        sorted_providers = sorted(times.items(), key=lambda x: x[1])
        winner = sorted_providers[0][0]
        winner_ns = sorted_providers[0][1]
        wins[winner] += 1
        for pname, t_ns in times.items():
            lead_ms = (t_ns - winner_ns) / 1e6  # positive = lag, 0 = winner
            leads_ms[pname].append(lead_ms)

    print(f"\n{'─'*60}")
    print(f"  {label}  (compared across {total} events with ≥2 providers)")
    print(f"{'─'*60}")
    if total == 0:
        print("  Not enough comparable events yet.")
        return

    header = f"  {'Provider':<14} {'#1 wins':>8} {'win%':>7} {'median_lag_ms':>14} {'p90_lag_ms':>11}"
    print(header)
    print(f"  {'-'*13} {'-'*8} {'-'*7} {'-'*14} {'-'*11}")

    rows = []
    for name in provider_names:
        lags = leads_ms.get(name, [])
        w = wins.get(name, 0)
        pct_w = 100 * w / total if total else 0
        med = statistics.median(lags) if lags else float('nan')
        p90 = pct(lags, 90) if len(lags) >= 10 else float('nan')
        rows.append((name, w, pct_w, med, p90))

    rows.sort(key=lambda r: r[3])  # sort by median lag
    for name, w, pct_w, med, p90 in rows:
        bar = '★' * round(pct_w / 10)
        print(f"  {name:<14} {w:>8} {pct_w:>6.1f}%  {med:>12.1f}ms  {p90:>9.1f}ms  {bar}")

def print_http_results(all_results: list[ProviderResults]):
    print(f"\n{'─'*60}")
    print(f"  HTTP RPC Latency  (eth_blockNumber, 30 calls each)")
    print(f"{'─'*60}")
    header = f"  {'Provider':<14} {'p50_ms':>8} {'p90_ms':>8} {'p99_ms':>8} {'min_ms':>8}"
    print(header)
    print(f"  {'-'*13} {'-'*8} {'-'*8} {'-'*8} {'-'*8}")

    rows = []
    for r in all_results:
        lats = sorted(r.http_latencies_ms)
        if not lats:
            continue
        p50 = pct(lats, 50) if len(lats) >= 2 else lats[0]
        p90 = pct(lats, 90) if len(lats) >= 10 else float('nan')
        p99 = pct(lats, 99) if len(lats) >= 20 else float('nan')
        rows.append((r.name, p50, p90, p99, min(lats)))
    rows.sort(key=lambda x: x[1])
    for name, p50, p90, p99, mn in rows:
        print(f"  {name:<14} {p50:>8.1f} {p90:>8.1f} {p99:>8.1f} {mn:>8.1f}")

# ── Main ──────────────────────────────────────────────────────────────────────

async def main(duration: int, env_path: str):
    env = load_env(env_path)
    providers = build_providers(env)

    if not providers:
        print(f"No providers found in {env_path}. Fill in at least one HTTPS+WSS pair.")
        return

    print(f"\nBSC RPC Benchmark  |  {len(providers)} provider(s)  |  {duration}s duration")
    print("Providers: " + ", ".join(p["name"] for p in providers))
    print("─" * 60)

    all_results = [ProviderResults(name=p["name"]) for p in providers]
    stop_event = asyncio.Event()

    tasks = []

    # HTTP tests (run once up front, ~3s each)
    print("\nRunning HTTP latency tests...")
    http_tasks = [test_http(p, r) for p, r in zip(providers, all_results)]
    await asyncio.gather(*http_tasks)
    print_http_results(all_results)

    # WSS listeners (run concurrently for full duration)
    print(f"\nStarting WSS listeners for {duration}s...")
    for p, r in zip(providers, all_results):
        tasks.append(asyncio.create_task(wss_listener(p, r, stop_event)))

    # Progress ticker
    async def ticker():
        for elapsed in range(duration):
            await asyncio.sleep(1)
            if elapsed % 10 == 9:
                async with g_lock:
                    nb = sum(1 for v in g_block_first.values() if len(v) >= 2)
                    nt = sum(1 for v in g_tx_first.values() if len(v) >= 2)
                print(f"  [{elapsed+1:3d}s] comparable blocks={nb}  comparable txs={nt}")
        stop_event.set()

    tasks.append(asyncio.create_task(ticker()))

    # Wait for ticker to fire stop_event (duration seconds), then force-cancel all
    try:
        await asyncio.wait_for(
            asyncio.gather(*tasks, return_exceptions=True),
            timeout=duration + 5
        )
    except asyncio.TimeoutError:
        pass
    for t in tasks:
        t.cancel()

    # Final analysis
    provider_names = [p["name"] for p in providers]
    print(f"\n{'═'*60}")
    print("  FINAL RESULTS")
    print(f"{'═'*60}")
    print_http_results(all_results)
    async with g_lock:
        analyse_race(g_block_first, provider_names, "WSS Block Delivery (newHeads)")
        analyse_race(g_tx_first,    provider_names, "WSS Pending Tx Delivery (newPendingTransactions)")

    print(f"\n{'─'*60}")
    print("  VERDICT for front-running:")
    print("  - Block delivery speed matters for TTL timing")
    print("  - Pending tx delivery speed is the critical metric")
    print("  - Smallest median_lag_ms on pending txs = best provider")
    print(f"{'─'*60}\n")

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--duration", type=int, default=60, help="WSS listen duration in seconds")
    parser.add_argument("--env",      type=str, default=".env",  help="Path to .env file")
    args = parser.parse_args()

    env_path = args.env
    if not os.path.isabs(env_path):
        env_path = os.path.join(os.path.dirname(__file__), env_path)

    asyncio.run(main(args.duration, env_path))
