"""
view_live_trades.py — summarise live paper-trade results.

Reads from lumina.trades (is_paper=1) — the canonical store. Falls back to
live_paper_trades.csv if CH unreachable.

Output:
  - Top-line: total trades, win%, PF, total $, $/day, recent vs older
  - By exit reason: SL / TP / trail / timeout
  - By KOL: $ contribution
  - Per-day breakdown
  - Last 10 closes (for tail watch)

Usage:
  python3 launchpad-snipe/tools/view_live_trades.py            # all-time
  python3 launchpad-snipe/tools/view_live_trades.py --hours 24  # last 24h
  python3 launchpad-snipe/tools/view_live_trades.py --tail 20   # last 20 closes
"""
import argparse
import csv
import os
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone

JST = timezone(timedelta(hours=9))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def fetch_trades(hours: int = None):
    """Fetch trades from CH (preferred) or fall back to CSV."""
    try:
        from db import get_client
        c = get_client()
        where = "WHERE is_paper = 1"
        if hours:
            where += f" AND closed_at >= now() - INTERVAL {hours} HOUR"
        where = "WHERE is_paper = 1"
        if hours:
            where += f" AND closed_at_ts >= now() - INTERVAL {hours} HOUR"
        rows = c.query(f"""
            SELECT closed_at_ts, dev_name, kol_name, exit_reason,
                   entry_mcap_usd, exit_mcap_usd, peak_mcap_seen,
                   pnl_usd, pnl_bnb, hold_seconds, gross_pct,
                   secs_to_kol
            FROM lumina.trades
            {where}
            ORDER BY closed_at_ts
        """).result_rows
        return [
            {
                "closed_at": r[0], "dev": r[1], "kol": r[2], "reason": r[3],
                "em": float(r[4] or 0), "ex": float(r[5] or 0),
                "peak": float(r[6] or 0),
                "pnl_usd": float(r[7] or 0), "pnl_bnb": float(r[8] or 0),
                "hold_s": float(r[9] or 0), "gross_pct": float(r[10] or 0),
                "secs_to_kol": float(r[11] or 0),
            }
            for r in rows
        ]
    except Exception as e:
        print(f"[fallback] CH unreachable ({e}); reading CSV", file=sys.stderr)
        path = "/home/kyi/LuminaV2/onchain/live_paper_trades.csv"
        if not os.path.exists(path):
            return []
        out = []
        with open(path) as f:
            for r in csv.DictReader(f):
                try:
                    out.append({
                        "closed_at": r.get("closed_at_ts", ""),
                        "dev": r.get("dev_name", ""), "kol": r.get("kol_name", ""),
                        "reason": r.get("exit_reason", ""),
                        "em": float(r.get("entry_mcap_usd") or 0),
                        "ex": float(r.get("exit_mcap_usd") or 0),
                        "peak": float(r.get("peak_mcap_seen") or 0),
                        "pnl_usd": float(r.get("pnl_usd") or 0),
                        "pnl_bnb": float(r.get("pnl_bnb") or 0),
                        "hold_s": float(r.get("hold_seconds") or 0),
                        "gross_pct": float(r.get("gross_pct") or 0),
                        "secs_to_kol": float(r.get("secs_to_kol") or 0),
                    })
                except (ValueError, TypeError):
                    continue
        return out


def fmt_top(trades):
    if not trades:
        return "  (no trades yet)"
    n = len(trades)
    wins = [t for t in trades if t["pnl_usd"] > 0]
    losses = [t for t in trades if t["pnl_usd"] < 0]
    total = sum(t["pnl_usd"] for t in trades)
    win_pct = 100 * len(wins) / n
    pf_num = sum(t["pnl_usd"] for t in wins)
    pf_den = -sum(t["pnl_usd"] for t in losses) or 1.0
    pf = pf_num / pf_den
    avg_w = (sum(t["pnl_usd"] for t in wins) / len(wins)) if wins else 0
    avg_l = (sum(t["pnl_usd"] for t in losses) / len(losses)) if losses else 0
    avg_hold = sum(t["hold_s"] for t in trades) / n
    avg_gross = sum(t["gross_pct"] for t in trades) / n
    return (f"  Trades:    {n}\n"
            f"  Win rate:  {win_pct:.1f}% ({len(wins)}W / {len(losses)}L)\n"
            f"  Total PnL: ${total:+,.2f} ({sum(t['pnl_bnb'] for t in trades):+.4f} BNB)\n"
            f"  PF:        {pf:.2f}\n"
            f"  Avg win:   ${avg_w:+.2f}    Avg loss: ${avg_l:+.2f}\n"
            f"  Avg hold:  {avg_hold:.1f}s   Avg gross %: {avg_gross:+.2f}%")


def fmt_by_reason(trades):
    by = defaultdict(lambda: {"n": 0, "wins": 0, "pnl": 0.0})
    for t in trades:
        b = by[t["reason"][:20]]
        b["n"] += 1
        if t["pnl_usd"] > 0: b["wins"] += 1
        b["pnl"] += t["pnl_usd"]
    rows = sorted(by.items(), key=lambda x: -x[1]["pnl"])
    out = ["  Reason                  n  win%       $total    $/trade"]
    for r, d in rows:
        wp = 100 * d["wins"] / max(1, d["n"])
        avg = d["pnl"] / max(1, d["n"])
        out.append(f"  {r:<22} {d['n']:>3}  {wp:>4.1f}%   ${d['pnl']:>+8.2f}  ${avg:>+7.2f}")
    return "\n".join(out)


def fmt_by_kol(trades):
    by = defaultdict(lambda: {"n": 0, "wins": 0, "pnl": 0.0})
    for t in trades:
        b = by[t["kol"]]
        b["n"] += 1
        if t["pnl_usd"] > 0: b["wins"] += 1
        b["pnl"] += t["pnl_usd"]
    rows = sorted(by.items(), key=lambda x: -x[1]["pnl"])
    out = ["  KOL    n  win%       $total    $/trade"]
    for k, d in rows:
        wp = 100 * d["wins"] / max(1, d["n"])
        avg = d["pnl"] / max(1, d["n"])
        out.append(f"  {k or '(none)':<5} {d['n']:>3}  {wp:>4.1f}%   ${d['pnl']:>+8.2f}  ${avg:>+7.2f}")
    return "\n".join(out)


def fmt_by_day(trades):
    by = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    for t in trades:
        d = t["closed_at"]
        if hasattr(d, "astimezone"):
            day = d.astimezone(JST).strftime("%Y-%m-%d (%a)")
        else:
            day = "all-time"
        by[day]["n"] += 1
        by[day]["pnl"] += t["pnl_usd"]
    out = ["  Day                       n   $total   $/day"]
    for day in sorted(by.keys()):
        d = by[day]
        out.append(f"  {day:<24} {d['n']:>3}  ${d['pnl']:>+7.0f}  ${d['pnl']:>+5.0f}")
    return "\n".join(out)


def fmt_tail(trades, n=10):
    rows = trades[-n:]
    out = [f"  Last {len(rows)} closes:"]
    out.append("  closed_at(JST)        kol  reason                em→ex (peak)               pnl")
    for t in rows:
        ts = t["closed_at"]
        if hasattr(ts, "astimezone"):
            ts_s = ts.astimezone(JST).strftime("%m-%d %H:%M:%S")
        else:
            ts_s = str(ts)[:19]
        em = t["em"]; ex = t["ex"]; pk = t["peak"]
        peak_ratio = f"({pk/em:.2f}x peak)" if em > 0 and pk > 0 else ""
        sym = "✓" if t["pnl_usd"] > 0 else "✗"
        out.append(f"  {ts_s}  {t['kol'] or '-':<3}  {t['reason'][:20]:<20}  "
                   f"${em:>5.0f}→${ex:>5.0f} {peak_ratio:<14}  "
                   f"{sym}${t['pnl_usd']:>+7.2f}")
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hours", type=int, default=None,
                    help="Limit to last N hours (default: all-time)")
    ap.add_argument("--tail", type=int, default=10, help="Show last N trades (default 10)")
    ap.add_argument("--watch", action="store_true", help="Refresh every 30s")
    args = ap.parse_args()
    if args.watch:
        import time as _t
        try:
            while True:
                os.system("clear")
                _print_summary(args)
                _t.sleep(30)
        except KeyboardInterrupt:
            return
        return
    _print_summary(args)


def _print_summary(args):

    title_h = f"last {args.hours}h" if args.hours else "all-time"
    now_str = datetime.now(JST).strftime("%H:%M:%S JST")
    print(f"╭─ Live paper trade results ({title_h}, as of {now_str}) ─" + "─"*15 + "╮")
    trades = fetch_trades(args.hours)
    if not trades:
        print("  (no trades yet)")
        print("╰" + "─"*68 + "╯")
        return
    print(fmt_top(trades))
    print()
    print("  ── By exit reason ──")
    print(fmt_by_reason(trades))
    print()
    print("  ── By KOL ──")
    print(fmt_by_kol(trades))
    print()
    print("  ── By day (JST) ──")
    print(fmt_by_day(trades))
    print()
    print(fmt_tail(trades, args.tail))
    print("╰" + "─"*68 + "╯")


if __name__ == "__main__":
    main()
