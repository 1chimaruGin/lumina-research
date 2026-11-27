#!/usr/bin/env python3
"""
Explain a spike: hand the researcher the measured event and ask why.

    python news_brief.py --date 2026-09-22 --top 5
    python news_brief.py --symbol AGTUSDT

The earlier test showed exchange announcements explain 0.5% of spikes, so a
feed alone will not answer this. What a feed cannot do and an agent can is go
looking -- and the asymmetry we have is that we know EXACTLY what happened and
when, down to the minute, from our own candles. So the question put to the
researcher is not "what is the news on AGT" but "AGT traded 525x its previous
minute at 03:28 UTC and ran +62.9% -- why".

That framing also makes the answer checkable: a cause must PRECEDE the spike.
An article published hours later describing the pump is coverage of the move,
not its cause, and that is the mistake this prompt spends most of its rules on.

Briefs are cached per (symbol, spike ts) so a token is researched once.
`none_found` is recorded like any other answer -- the share of spikes with no
findable cause is a measurement we want, not a failure.
"""

from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import argparse
import json
import re
import sqlite3
import subprocess
from pathlib import Path

import pandas as pd

from vss.config import DATA_DIR

HERE = Path(__file__).resolve().parent
PROMPT = HERE / "news/BRIEF_PROMPT.md"
OUT = DATA_DIR / "news"
DB = HERE / "live/live.db"


def announcements(coin: str, ts: int, days: int = 30) -> str:
    """Tier 1 rows we already hold for this coin, before the spike."""
    p = OUT / "announcements.parquet"
    if not p.exists():
        return "  (none held)"
    N = pd.read_parquet(p)
    N = N[(N.coin == coin) & (N.published_ts < ts) &
          (N.published_ts > ts - days*86_400_000)]
    if N.empty:
        return f"  (none in our feed for {coin} in the {days} days before the spike)"
    return "\n".join(
        f"  - {pd.Timestamp(r.published_ts, unit='ms'):%Y-%m-%d %H:%M} UTC "
        f"[{r.event_type}] {r.title}  {r.url}"
        for _, r in N.sort_values("published_ts", ascending=False).head(8).iterrows())


def build_prompt(r) -> str:
    t = PROMPT.read_text()
    coin = re.sub(r"USDT$", "", r.symbol)
    rep = {
        "COIN": coin, "SYMBOL": r.symbol, "VENUE": r.venue,
        "SPIKE_UTC": pd.Timestamp(r.ts, unit="ms").strftime("%Y-%m-%d %H:%M"),
        "R5": f"{r.r5:,.0f}", "R1": f"{r.r1:,.0f}", "QV": f"{r.qv:,.0f}",
        "MOVE": f"{r.spike_cl*100:+.2f}%" if pd.notna(r.spike_cl) else "unknown",
        "PEAK": f"{r.max_gain*100:+.1f}%" if pd.notna(r.max_gain) else "still running",
        "WPRE": f"{r.worst_pre*100:+.1f}%" if pd.notna(r.worst_pre) else "unknown",
        "BARS": str(int(r.bars or 0)),
        "ANNOUNCEMENTS": announcements(coin, int(r.ts)),
    }
    for k, v in rep.items():
        t = t.replace("{{" + k + "}}", v)
    return t


def parse(text: str) -> dict:
    """Pull the structured fields back out; keep the prose as written."""
    # fields wrap over several lines, so capture until the next FIELD: or a
    # fenced block ends -- a single-line regex silently truncates the answer
    FIELDS = ("TLDR", "CAUSE", "CONFIDENCE", "EVENTS", "TIMING", "CONTRADICTIONS")

    def grab(key, default=""):
        nxt = "|".join(f for f in FIELDS if f != key)
        m = re.search(rf"^{key}:\s*(.*?)(?=^\s*(?:{nxt}):|^```|\Z)",
                      text, re.M | re.S | re.I)
        return " ".join(m.group(1).split()) if m else default
    urls = re.findall(r"https?://[^\s\]\)]+", text)
    return {"tldr": grab("TLDR"), "cause": grab("CAUSE", "none_found").lower(),
            "confidence": grab("CONFIDENCE", "none_found").lower(),
            "timing": grab("TIMING"), "contradictions": grab("CONTRADICTIONS"),
            "n_sources": len(set(urls)), "raw": text}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date")
    ap.add_argument("--symbol")
    ap.add_argument("--venue", default="binance")
    ap.add_argument("--top", type=int, default=5)
    ap.add_argument("--model", default="claude-sonnet-5")
    a = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    cache = OUT / "briefs.json"
    briefs = json.loads(cache.read_text()) if cache.exists() else {}

    c = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    q = ("select venue, symbol, ts, date, r5, r1, qv, spike_cl, max_gain, "
         "worst_pre, bars, pct from spikes where 1=1")
    p: list = []
    if a.symbol:
        q += " and symbol = ?"
        p.append(a.symbol)
    if a.date:
        q += " and date = ? and venue = ?"
        p += [a.date, a.venue]
    q += " order by max_gain desc limit ?"
    p.append(a.top)
    R = pd.read_sql(q, c, params=p)
    if R.empty:
        print("  no spikes matched")
        return 1

    for _, r in R.iterrows():
        key = f"{r.symbol}@{int(r.ts)}"
        if key in briefs:
            print(f"  {key}: cached ({briefs[key]['cause']})")
            continue
        print(f"\n  researching {key}  peak "
              f"{'running' if pd.isna(r.max_gain) else format(r.max_gain, '+.1%')} ...",
              flush=True)
        out = subprocess.run(
            ["claude", "-p", build_prompt(r), "--model", a.model,
             "--allowed-tools", "WebSearch", "WebFetch"],
            capture_output=True, text=True, timeout=900)
        if out.returncode != 0 or not out.stdout.strip():
            print(f"    failed: {out.stderr[:200]}")
            continue
        b = parse(out.stdout)
        b.update({"symbol": r.symbol, "ts": int(r.ts), "venue": r.venue,
                  "date": r.date, "peak": None if pd.isna(r.max_gain) else float(r.max_gain)})
        briefs[key] = b
        cache.write_text(json.dumps(briefs, indent=1))
        print(f"    cause={b['cause']} confidence={b['confidence']} "
              f"sources={b['n_sources']}")
        print(f"    {b['tldr'][:150]}")

    done = [b for b in briefs.values()]
    if done:
        found = sum(1 for b in done if b["cause"] != "none_found")
        print(f"\n  {len(done)} briefs cached; {found} found a cause "
              f"({found/len(done):.0%})")
    print(f"  -> {cache}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
