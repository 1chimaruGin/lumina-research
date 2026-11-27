#!/usr/bin/env python3
"""
QuickNode usage monitor — reads QUICKNODE_ADMIN_API_KEY from .env
Shows: total credits, per-endpoint breakdown, top methods.

Usage:
    python3 tools/qn_usage.py              # billing period (matches website, default)
    python3 tools/qn_usage.py --watch      # live refresh every 60s (Ctrl+C to stop)
    python3 tools/qn_usage.py --week       # last 7 days
    python3 tools/qn_usage.py --month      # current UTC month
    python3 tools/qn_usage.py --from 2026-04-01 --to 2026-04-17
"""

import argparse
import datetime
import json
import os
import sys
import time
import urllib.request

BASE = "https://api.quicknode.com/v0/usage/rpc"


# ── .env loader ──────────────────────────────────────────────────────────────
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


# ── HTTP helper ───────────────────────────────────────────────────────────────
def get(url: str, api_key: str, params: dict = None) -> dict:
    if params:
        qs = "&".join(f"{k}={v}" for k, v in params.items() if v is not None)
        if qs:
            url = f"{url}?{qs}"
    req = urllib.request.Request(url, headers={
        "accept": "application/json",
        "x-api-key": api_key,
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64; rv:124.0) Gecko/20100101 Firefox/124.0",
    })
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        raise RuntimeError(f"HTTP {e.code} {e.reason} — {body}")


# ── Formatting helpers ────────────────────────────────────────────────────────
def fmt_credits(n) -> str:
    if n is None:
        return "N/A"
    n = int(n)
    if n >= 1_000_000_000:
        return f"{n/1_000_000_000:.2f}B"
    if n >= 1_000_000:
        return f"{n/1_000_000:.2f}M"
    if n >= 1_000:
        return f"{n/1_000:.1f}K"
    return str(n)


def bar(used: int, limit: int, width: int = 30) -> str:
    if limit <= 0:
        return "[" + "?" * width + "]"
    filled = min(int(used / limit * width), width)
    pct = used / limit * 100
    color = "\033[91m" if pct > 80 else "\033[93m" if pct > 50 else "\033[92m"
    reset = "\033[0m"
    return f"{color}[{'█' * filled}{'░' * (width - filled)}]{reset} {pct:.1f}%"


def ts_to_date(ts: int) -> str:
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


# ── Time range helpers ────────────────────────────────────────────────────────
def today_range():
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    start = datetime.datetime(now.year, now.month, now.day)
    return int(start.timestamp()), int(now.timestamp())


def week_range():
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    start = now - datetime.timedelta(days=7)
    return int(start.timestamp()), int(now.timestamp())


def month_range():
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    start = datetime.datetime(now.year, now.month, 1)
    return int(start.timestamp()), int(now.timestamp())


def parse_date(s: str) -> int:
    return int(datetime.datetime.strptime(s, "%Y-%m-%d").timestamp())


# ── Report sections ───────────────────────────────────────────────────────────
def section(title: str):
    print(f"\n\033[1m{'─' * 60}\033[0m")
    print(f"\033[1m  {title}\033[0m")
    print(f"\033[1m{'─' * 60}\033[0m")


def report_total(data: dict):
    section("TOTAL USAGE")
    d = data.get("data", {})
    used      = d.get("credits_used") or 0
    remaining = d.get("credits_remaining") or 0
    limit     = d.get("limit") or 0
    overages  = d.get("overages") or 0

    print(f"  Period:    {ts_to_date(d.get('start_time', 0))}  →  {ts_to_date(d.get('end_time', 0))}")
    print(f"  Used:      {fmt_credits(used):>10}  credits")
    print(f"  Remaining: {fmt_credits(remaining):>10}  credits")
    print(f"  Limit:     {fmt_credits(limit):>10}  credits")
    if limit > 0:
        print(f"  Progress:  {bar(used, limit)}")
    if overages > 0:
        usd = overages * 0.62 / 1_000_000
        print(f"  \033[91mOverage:   {fmt_credits(overages)} credits  (≈ ${usd:.2f} at $0.62/M)\033[0m")


def report_by_endpoint(data: dict):
    section("USAGE BY ENDPOINT")
    endpoints = data.get("data", {}).get("endpoints", [])
    if not endpoints:
        print("  (no data)")
        return

    endpoints.sort(key=lambda e: e.get("credits_used", 0), reverse=True)
    for ep in endpoints:
        name     = ep.get("label") or ep.get("name", "?")
        chain    = ep.get("chain", "?")
        network  = ep.get("network", "")
        status   = ep.get("status", "?")
        used     = ep.get("credits_used", 0)
        requests = ep.get("requests", 0)

        status_color = "\033[92m" if status == "active" else "\033[90m"
        print(f"\n  {name}  [{chain}/{network}]  "
              f"{status_color}{status}\033[0m")
        print(f"    Credits: {fmt_credits(used):>10}   Requests: {fmt_credits(requests)}")

        methods = ep.get("methods_breakdown", [])
        if methods:
            methods.sort(key=lambda m: m.get("credits_used", 0), reverse=True)
            print(f"    Top methods:")
            for m in methods[:8]:
                mname  = m.get("method_name", "?")
                mcred  = m.get("credits_used", 0)
                arc    = " [archive]" if m.get("archive") else ""
                print(f"      {mname:<40} {fmt_credits(mcred):>8} CU{arc}")


def report_by_method(data: dict):
    section("USAGE BY METHOD (all endpoints combined)")
    methods = data.get("data", {}).get("methods", [])
    if not methods:
        print("  (no data)")
        return

    methods.sort(key=lambda m: m.get("credits_used", 0), reverse=True)
    total = sum(m.get("credits_used", 0) for m in methods)
    print(f"  {'Method':<42} {'Credits':>10}  {'Share':>6}")
    print(f"  {'─'*42} {'─'*10}  {'─'*6}")
    for m in methods[:20]:
        name  = m.get("method_name", "?")
        cred  = m.get("credits_used", 0)
        share = cred / total * 100 if total > 0 else 0
        arc   = " *" if m.get("archive") else ""
        print(f"  {name+arc:<42} {fmt_credits(cred):>10}  {share:>5.1f}%")
    if len(methods) > 20:
        rest = sum(m.get("credits_used", 0) for m in methods[20:])
        print(f"  {'... (' + str(len(methods)-20) + ' more)':<42} {fmt_credits(rest):>10}")


def report_by_tag(data: dict):
    tags = data.get("data", {}).get("tags", [])
    if not tags:
        return
    section("USAGE BY TAG")
    tags.sort(key=lambda t: t.get("credits_used", 0), reverse=True)
    for t in tags:
        label    = t.get("label", "?")
        used     = t.get("credits_used", 0)
        requests = t.get("requests", 0)
        print(f"  {label:<30} {fmt_credits(used):>10} CU   {fmt_credits(requests):>8} reqs")


# ── Cost projection ───────────────────────────────────────────────────────────
def projection(total_data: dict, start: int, end: int):
    section("COST PROJECTION")
    d = total_data.get("data", {})
    used     = d.get("credits_used") or 0
    limit    = d.get("limit") or 0
    overages = d.get("overages") or 0

    duration_sec = max(end - start, 1)
    now          = int(datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None).timestamp())
    month_start  = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None).replace(day=1, hour=0, minute=0, second=0)
    month_end    = (month_start + datetime.timedelta(days=32)).replace(day=1)
    month_secs   = (month_end - month_start).total_seconds()
    elapsed_secs = (datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) - month_start).total_seconds()

    if elapsed_secs > 0:
        rate_per_sec = used / duration_sec
        projected_month = rate_per_sec * month_secs
        projected_overage = max(0, projected_month - limit)
        usd = projected_overage * 0.62 / 1_000_000

        print(f"  Rate:             {fmt_credits(int(rate_per_sec * 3600)):>10} CU/hour")
        print(f"  Projected/month:  {fmt_credits(int(projected_month)):>10} CU")
        if limit > 0:
            print(f"  Plan limit:       {fmt_credits(limit):>10} CU")
        if projected_overage > 0:
            print(f"  \033[91mProjected overage:{fmt_credits(int(projected_overage)):>10} CU  (≈ ${usd:.2f}/month)\033[0m")
        else:
            print(f"  \033[92mNo overage projected\033[0m")


# ── Main ─────────────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(description="QuickNode usage monitor")
    grp = parser.add_mutually_exclusive_group()
    grp.add_argument("--billing", action="store_true", help="QuickNode billing period (matches website, default)")
    grp.add_argument("--week",    action="store_true", help="Last 7 days")
    grp.add_argument("--month",   action="store_true", help="Current UTC month")
    parser.add_argument("--from",  dest="from_date", metavar="YYYY-MM-DD")
    parser.add_argument("--to",    dest="to_date",   metavar="YYYY-MM-DD")
    parser.add_argument("--watch", action="store_true", help="Live refresh every 60s")
    parser.add_argument("--json",  action="store_true", help="Dump raw JSON")
    args = parser.parse_args()

    # Find .env (check script dir and parent)
    script_dir = os.path.dirname(os.path.abspath(__file__))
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
        print("ERROR: QUICKNODE_ADMIN_API_KEY not found in .env or environment", file=sys.stderr)
        sys.exit(1)

    # Time range
    if args.week:
        start, end = week_range()
        label  = "Last 7 days"
        params = {"start_time": start, "end_time": end}
    elif args.month:
        start, end = month_range()
        label  = "Current UTC month"
        params = {"start_time": start, "end_time": end}
    elif args.from_date or args.to_date:
        start = parse_date(args.from_date) if args.from_date else today_range()[0]
        end   = parse_date(args.to_date)   if args.to_date   else today_range()[1]
        label  = f"{args.from_date or '?'} → {args.to_date or 'now'}"
        params = {"start_time": start, "end_time": end}
    else:
        # No time params — QuickNode returns its own billing window (matches website)
        label  = "Billing period (QuickNode default)"
        params = {}
        start  = end = None

    prev_used = None
    iteration = 0

    while True:
        # ── Header ────────────────────────────────────────────────────────────
        if args.watch and iteration > 0:
            os.system("clear")
        if not args.watch or iteration == 0:
            print(f"\n\033[1m QuickNode Usage Monitor  —  {label}\033[0m")
        else:
            now_str = datetime.datetime.now(datetime.timezone.utc).strftime("%H:%M:%S UTC")
            print(f"\n\033[1m QuickNode Usage Monitor  —  {label}  [LIVE · {now_str}]\033[0m")

        # ── Fetch ─────────────────────────────────────────────────────────────
        try:
            total    = get(BASE,                    api_key, params)
            by_ep    = get(f"{BASE}/by-endpoint",   api_key, params)
            by_meth  = get(f"{BASE}/by-method",     api_key, params)
            by_tag   = get(f"{BASE}/by-tag",        api_key, params)
        except Exception as e:
            print(f"\n\033[91mAPI error: {e}\033[0m")
            print("\033[93mCheck: dashboard.quicknode.com/api-keys → generate an Admin API key\033[0m")
            print("\033[93mNote:  Admin API requires a paid QuickNode plan\033[0m")
            if not args.watch:
                sys.exit(1)
            print("  Retrying in 60s...")
            time.sleep(60)
            continue

        if args.json:
            print(json.dumps({
                "total": total, "by_endpoint": by_ep,
                "by_method": by_meth, "by_tag": by_tag
            }, indent=2))
            return

        # ── API error check ───────────────────────────────────────────────────
        for name, resp in [("total", total), ("by-endpoint", by_ep),
                            ("by-method", by_meth), ("by-tag", by_tag)]:
            if resp.get("error"):
                print(f"\033[91m[{name}] API error: {resp['error']}\033[0m")

        report_total(total)

        # ── Delta line (watch mode) ───────────────────────────────────────────
        d    = total.get("data", {})
        used = d.get("credits_used") or 0
        if args.watch and prev_used is not None:
            delta     = used - prev_used
            delta_str = f"+{fmt_credits(delta)}" if delta >= 0 else fmt_credits(delta)
            color = "\033[91m" if delta > 100_000 else "\033[93m" if delta > 0 else "\033[92m"
            print(f"  Delta (1m): {color}{delta_str:>10}  credits\033[0m")
        prev_used = used

        report_by_endpoint(by_ep)
        report_by_method(by_meth)
        report_by_tag(by_tag)

        # ── Projection ────────────────────────────────────────────────────────
        api_start = d.get("start_time") or start
        api_end   = d.get("end_time")   or end
        if api_start and api_end:
            projection(total, api_start, api_end)
        print()

        if not args.watch:
            break

        next_ts = (datetime.datetime.now(datetime.timezone.utc) +
                   datetime.timedelta(seconds=60)).strftime("%H:%M:%S UTC")
        print(f"  \033[90mNext refresh at {next_ts} — Ctrl+C to stop\033[0m")
        try:
            time.sleep(60)
        except KeyboardInterrupt:
            print("\n[WATCH] Stopped.")
            return

        iteration += 1


if __name__ == "__main__":
    main()
