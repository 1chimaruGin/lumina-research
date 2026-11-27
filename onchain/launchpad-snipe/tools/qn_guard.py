#!/usr/bin/env python3
"""
QuickNode usage guard — background daemon.
Checks CU usage every 60s. Alerts on leaks and over-budget projections.

LEAK alert:   CU rate exceeds idle threshold but no probe/sniper process running.
BUDGET alert: Monthly projected CU exceeds configured cap.

Usage:
    python3 tools/qn_guard.py              # runs forever (Ctrl+C to stop)
    python3 tools/qn_guard.py --once       # single check then exit
    nohup python3 tools/qn_guard.py &      # background (logs to nohup.out)
    tmux new -d -s guard 'python3 tools/qn_guard.py'

Thresholds (set in .env or use defaults):
    QN_GUARD_MAX_IDLE_CU_HOUR=500000   # CU/hr alert when idle (default: 500K)
    QN_GUARD_MAX_MONTHLY_CU=20000000   # projected monthly alert cap (default: 20M)
    QN_GUARD_INTERVAL_SEC=60           # check interval in seconds (default: 60)
"""

import argparse
import datetime
import json
import os
import subprocess
import sys
import time
import urllib.request

BASE = "https://api.quicknode.com/v0/usage/rpc"

# Defaults if not set in .env
_DEFAULTS = {
    "QN_GUARD_MAX_IDLE_CU_HOUR": 500_000,    # 500K CU/hr is suspicious when idle
    "QN_GUARD_MAX_MONTHLY_CU":   40_000_000,  # 20M = 25% of 80M plan limit
    "QN_GUARD_INTERVAL_SEC":     60,
}

# Process names that count as "sniper running" (partial match, case-sensitive)
_SNIPER_PROCS = ["./probe", "./snipe", "probe", "snipe"]


# ── Helpers ───────────────────────────────────────────────────────────────────
def load_env(path: str) -> dict:
    env = {}
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                eq = line.find("=")
                if eq == -1:
                    continue
                env[line[:eq]] = line[eq + 1:]
    except FileNotFoundError:
        pass
    return env


def api_get(url: str, api_key: str) -> dict:
    req = urllib.request.Request(url, headers={
        "accept": "application/json",
        "x-api-key": api_key,
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64; rv:124.0) Gecko/20100101 Firefox/124.0",
    })
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read())


def fmt_cu(n: int) -> str:
    if n >= 1_000_000_000:
        return f"{n/1_000_000_000:.2f}B"
    if n >= 1_000_000:
        return f"{n/1_000_000:.2f}M"
    if n >= 1_000:
        return f"{n/1_000:.1f}K"
    return str(n)


def is_sniper_running() -> bool:
    """Return True if a probe/sniper binary is running (not python, not grep)."""
    try:
        out = subprocess.check_output(["ps", "aux"], text=True, stderr=subprocess.DEVNULL)
        for line in out.splitlines():
            # Skip python scripts and grep itself
            if "python" in line or "grep" in line:
                continue
            for name in _SNIPER_PROCS:
                if name in line:
                    return True
    except Exception:
        pass
    return False


def log(msg: str, level: str = "INFO"):
    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    colors = {
        "INFO":  "\033[0m",
        "OK":    "\033[92m",
        "WARN":  "\033[93m",
        "ALERT": "\033[91m",
    }
    tags = {
        "INFO":  " [INFO] ",
        "OK":    "  [OK]  ",
        "WARN":  " [WARN] ",
        "ALERT": "[ALERT] ",
    }
    c     = colors.get(level, "\033[0m")
    tag   = tags.get(level, " [???]  ")
    print(f"{ts}  {c}{tag}{msg}\033[0m", flush=True)


# ── Core check ────────────────────────────────────────────────────────────────
def run_check(api_key: str, thresholds: dict, prev_used: int, prev_ts: float):
    """
    Fetch current billing-period usage, evaluate alerts.
    Returns (current_credits_used, current_timestamp).
    """
    try:
        data = api_get(BASE, api_key)
    except Exception as e:
        log(f"API fetch failed: {e}", "WARN")
        return prev_used, prev_ts

    d         = data.get("data", {})
    used      = d.get("credits_used") or 0
    remaining = d.get("credits_remaining") or 0
    limit     = d.get("limit") or 0
    now_ts    = time.time()

    # ── Rate & leak detection ─────────────────────────────────────────────────
    if prev_used is not None and prev_ts is not None:
        elapsed   = max(now_ts - prev_ts, 1)
        delta     = used - prev_used
        rate_hour = delta * 3600 / elapsed
        running   = is_sniper_running()
        state     = "RUNNING" if running else "IDLE"

        if not running and rate_hour > thresholds["max_idle_cu_hour"]:
            log(
                f"LEAK — {fmt_cu(int(rate_hour))} CU/hr consumed, no probe/sniper running "
                f"(+{fmt_cu(delta)} in {int(elapsed)}s)  total={fmt_cu(used)}",
                "ALERT"
            )
        else:
            log(
                f"+{fmt_cu(delta)} in {int(elapsed)}s  "
                f"rate={fmt_cu(int(rate_hour))}/hr  "
                f"total={fmt_cu(used)}  {state}",
                "INFO"
            )
    else:
        running = is_sniper_running()
        log(
            f"First check — total={fmt_cu(used)}  remaining={fmt_cu(remaining)}  "
            f"limit={fmt_cu(limit)}  {'RUNNING' if running else 'IDLE'}",
            "INFO"
        )

    # ── Monthly projection ────────────────────────────────────────────────────
    api_start = d.get("start_time")
    api_end   = d.get("end_time")

    if api_start and api_end and used > 0:
        now_dt      = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        month_start = now_dt.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        month_end   = (month_start + datetime.timedelta(days=32)).replace(day=1)
        month_secs  = (month_end - month_start).total_seconds()

        billing_dur = max(api_end - api_start, 1)
        rate_sec    = used / billing_dur
        projected   = int(rate_sec * month_secs)

        overage_cu  = max(0, projected - limit) if limit > 0 else 0
        usd_overage = overage_cu * 0.62 / 1_000_000

        if limit > 0 and projected > limit:
            # Actual overage — money on the line
            log(
                f"OVERAGE RISK — projected {fmt_cu(projected)}/month exceeds plan limit "
                f"{fmt_cu(limit)} — est extra cost ≈${usd_overage:.2f}",
                "ALERT"
            )
        elif limit > 0 and projected > limit * 0.8:
            # Approaching plan limit — no overage yet
            log(
                f"Approaching limit — projected {fmt_cu(projected)}/month > 80% of "
                f"plan limit {fmt_cu(limit)}",
                "WARN"
            )
        elif thresholds["max_monthly_cu"] and projected > thresholds["max_monthly_cu"]:
            # Over personal target — no extra charges, just informational
            log(
                f"Rate note: projected {fmt_cu(projected)}/month at current usage rate "
                f"(target: {fmt_cu(thresholds['max_monthly_cu'])}, "
                f"plan limit: {fmt_cu(limit)}, no overage risk)",
                "INFO"
            )
        else:
            log(f"Projected {fmt_cu(projected)}/month — within budget", "OK")

    return used, now_ts


# ── Main ─────────────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(description="QuickNode usage guard daemon")
    parser.add_argument("--once",     action="store_true",
                        help="Run a single check then exit")
    parser.add_argument("--interval", type=int, default=None,
                        help="Override check interval in seconds")
    args = parser.parse_args()

    # Load .env
    script_dir = os.path.dirname(os.path.abspath(__file__))
    env = {}
    for candidate in [
        os.path.join(script_dir, "../.env"),
        os.path.join(os.getcwd(), ".env"),
        ".env",
    ]:
        env = load_env(candidate)
        if env:
            break

    api_key = env.get("QUICKNODE_ADMIN_API_KEY") or os.environ.get("QUICKNODE_ADMIN_API_KEY")
    if not api_key:
        print("ERROR: QUICKNODE_ADMIN_API_KEY not set in .env or environment", file=sys.stderr)
        sys.exit(1)

    thresholds = {
        "max_idle_cu_hour": int(env.get("QN_GUARD_MAX_IDLE_CU_HOUR",
                                        _DEFAULTS["QN_GUARD_MAX_IDLE_CU_HOUR"])),
        "max_monthly_cu":   int(env.get("QN_GUARD_MAX_MONTHLY_CU",
                                        _DEFAULTS["QN_GUARD_MAX_MONTHLY_CU"])),
        "interval":         args.interval or int(env.get("QN_GUARD_INTERVAL_SEC",
                                                         _DEFAULTS["QN_GUARD_INTERVAL_SEC"])),
    }

    print(
        f"\n\033[1m QuickNode Guard\033[0m"
        f"  idle alert: >{fmt_cu(thresholds['max_idle_cu_hour'])} CU/hr"
        f"  |  monthly cap: {fmt_cu(thresholds['max_monthly_cu'])} CU"
        f"  |  interval: {thresholds['interval']}s"
    )
    if not args.once:
        print("  Running forever. Ctrl+C to stop.\n")
    else:
        print()

    prev_used = None
    prev_ts   = None

    while True:
        prev_used, prev_ts = run_check(api_key, thresholds, prev_used, prev_ts)

        if args.once:
            break

        try:
            time.sleep(thresholds["interval"])
        except KeyboardInterrupt:
            print("\n[GUARD] Stopped.")
            break


if __name__ == "__main__":
    main()
