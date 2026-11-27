#!/usr/bin/env python3
"""
qn_watchdog.py — QuickNode usage watchdog.

Polls usage every INTERVAL seconds. Terminates monitored processes if usage
approaches HARD_CAP. Designed to run alongside live_paper_trade.py (and any
other long-running RPC consumers) to prevent going over a user-set cap.

Thresholds:
  WARN   at  80% of HARD_CAP (log-only)
  KILL   at  95% of HARD_CAP (terminates matched processes)
  ABORT  at 100% of HARD_CAP (hard kill + disables cron until manually restarted)

Matched processes (killed on trip):
  - live_paper_trade.py
  - run_weekly_pipeline.py
  - fetch_prices.py

Usage:
  python3 tools/qn_watchdog.py                           # default: 40M cap, 60s poll
  python3 tools/qn_watchdog.py --hard-cap 40000000       # custom cap
  python3 tools/qn_watchdog.py --interval 30             # poll faster
  nohup python3 tools/qn_watchdog.py > /tmp/qn_watchdog.log 2>&1 &
"""
import argparse
import datetime
import json
import os
import signal
import subprocess
import sys
import time
import urllib.request

BASE = "https://api.quicknode.com/v0/usage/rpc"

# Processes we'll terminate when usage gets close to HARD_CAP
MONITORED_PROCS = [
    "live_paper_trade.py",
    "run_weekly_pipeline.py",
    "fetch_prices.py",
]


def load_env():
    for candidate in ["/home/kyi/LuminaV2/onchain/launchpad-snipe/.env",
                      "launchpad-snipe/.env", ".env", "../launchpad-snipe/.env"]:
        try:
            with open(candidate) as f:
                env = {}
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    env[k.strip()] = v.strip()
                if env:
                    return env
        except FileNotFoundError:
            continue
    return {}


def api_usage(api_key: str) -> dict:
    req = urllib.request.Request(BASE, headers={
        "accept": "application/json",
        "x-api-key": api_key,
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64; rv:124.0) Gecko/20100101 Firefox/124.0",
    })
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read())


def fmt_cu(n: int) -> str:
    if n >= 1_000_000_000:
        return f"{n/1_000_000_000:.2f}B"
    if n >= 1_000_000:
        return f"{n/1_000_000:.2f}M"
    if n >= 1_000:
        return f"{n/1_000:.1f}K"
    return str(n)


JST = datetime.timezone(datetime.timedelta(hours=9))


def log(msg: str, level: str = "INFO"):
    ts = datetime.datetime.now(JST).strftime("%Y-%m-%d %H:%M:%S JST")
    colors = {"INFO": "\033[0m", "OK": "\033[92m", "WARN": "\033[93m",
              "KILL": "\033[91m", "ABORT": "\033[41;97m"}
    tags   = {"INFO": " [INFO] ", "OK": "  [OK]  ", "WARN": " [WARN] ",
              "KILL": " [KILL] ", "ABORT": "[ABORT] "}
    c   = colors.get(level, "\033[0m")
    tag = tags.get(level, " [???]  ")
    print(f"{ts}  {c}{tag}{msg}\033[0m", flush=True)


def find_procs() -> list[tuple[int, str]]:
    """Return list of (pid, cmdline_prefix) for monitored processes."""
    try:
        out = subprocess.check_output(["ps", "-eo", "pid,args", "--no-headers"],
                                      text=True, stderr=subprocess.DEVNULL)
    except Exception:
        return []
    found = []
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        # split pid from rest
        parts = line.split(None, 1)
        if len(parts) < 2:
            continue
        try:
            pid = int(parts[0])
        except ValueError:
            continue
        cmd = parts[1]
        # Skip ourselves and grep
        if "qn_watchdog" in cmd or "grep" in cmd:
            continue
        for name in MONITORED_PROCS:
            if name in cmd:
                found.append((pid, cmd[:100]))
                break
    return found


def kill_procs(pids: list[tuple[int, str]], sig=signal.SIGTERM, label="SIGTERM"):
    if not pids:
        log(f"{label}: no monitored procs to kill", "INFO")
        return
    for pid, cmd in pids:
        try:
            os.kill(pid, sig)
            log(f"{label} sent to PID={pid}  cmd={cmd}", "KILL")
        except ProcessLookupError:
            pass
        except PermissionError as e:
            log(f"no permission to kill PID={pid}: {e}", "WARN")


def run_check(api_key: str, hard_cap: int, prev_used: int, prev_ts: float,
              killed_once: bool) -> tuple[int, float, bool]:
    try:
        data = api_usage(api_key)
    except Exception as e:
        log(f"API fetch failed: {e}", "WARN")
        return prev_used, prev_ts, killed_once

    d     = data.get("data", {})
    used  = d.get("credits_used") or 0
    limit = d.get("limit") or 0
    now_ts = time.time()

    # Rate calc
    rate_str = ""
    if prev_used is not None and prev_ts is not None:
        elapsed = max(now_ts - prev_ts, 1)
        delta = used - prev_used
        rate_hour = delta * 3600 / elapsed
        rate_str = f"  rate={fmt_cu(int(rate_hour))}/hr  Δ+{fmt_cu(delta)}"

    headroom = hard_cap - used
    pct = 100 * used / hard_cap if hard_cap else 0

    # ── Threshold logic ──────────────────────────────────────────────────────
    if used >= hard_cap:
        level = "ABORT"
    elif used >= hard_cap * 0.95:
        level = "KILL"
    elif used >= hard_cap * 0.80:
        level = "WARN"
    else:
        level = "OK"

    msg = (f"used={fmt_cu(used)}/{fmt_cu(hard_cap)} ({pct:.1f}%)  "
           f"headroom={fmt_cu(headroom)}  plan_limit={fmt_cu(limit)}{rate_str}")
    log(msg, level)

    # ── Actions ──────────────────────────────────────────────────────────────
    if level in ("KILL", "ABORT") and not killed_once:
        procs = find_procs()
        if procs:
            log(f"Killing {len(procs)} monitored process(es)", level)
            kill_procs(procs, signal.SIGTERM, label="SIGTERM")
            time.sleep(5)
            # Re-check, SIGKILL any stragglers
            still = find_procs()
            if still:
                kill_procs(still, signal.SIGKILL, label="SIGKILL")
        else:
            log("No monitored processes found — nothing to kill", "WARN")
        killed_once = True
    elif level in ("KILL", "ABORT") and killed_once:
        # Already killed — just verify nothing restarted
        procs = find_procs()
        if procs:
            log(f"Procs respawned! Killing again", level)
            kill_procs(procs, signal.SIGKILL, label="SIGKILL")

    # Reset killed_once if usage dropped back below KILL threshold
    if killed_once and used < hard_cap * 0.90:
        log("Usage back below 90% — re-arming watchdog", "OK")
        killed_once = False

    return used, now_ts, killed_once


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hard-cap", type=int, default=40_000_000,
                    help="Hard cap in CU credits (default 40M)")
    ap.add_argument("--interval", type=int, default=60,
                    help="Poll interval in seconds (default 60)")
    ap.add_argument("--api-key", help="Override QUICKNODE_ADMIN_API_KEY")
    ap.add_argument("--once", action="store_true")
    args = ap.parse_args()

    env = load_env()
    api_key = (args.api_key or env.get("QUICKNODE_ADMIN_API_KEY")
               or os.environ.get("QUICKNODE_ADMIN_API_KEY"))
    if not api_key:
        print("ERROR: QUICKNODE_ADMIN_API_KEY not set", file=sys.stderr)
        sys.exit(1)

    print(f"\n\033[1m QuickNode Watchdog\033[0m")
    print(f"  HARD_CAP: {fmt_cu(args.hard_cap)}  WARN@80%={fmt_cu(int(args.hard_cap*0.8))}  "
          f"KILL@95%={fmt_cu(int(args.hard_cap*0.95))}")
    print(f"  Interval: {args.interval}s")
    print(f"  Monitors: {', '.join(MONITORED_PROCS)}")
    print()

    prev_used, prev_ts, killed_once = None, None, False

    while True:
        prev_used, prev_ts, killed_once = run_check(
            api_key, args.hard_cap, prev_used, prev_ts, killed_once
        )
        if args.once:
            break
        try:
            time.sleep(args.interval)
        except KeyboardInterrupt:
            print("\n[WATCHDOG] Stopped.")
            break


if __name__ == "__main__":
    main()
