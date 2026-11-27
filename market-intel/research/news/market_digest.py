#!/usr/bin/env python3
"""
What is coming across the whole token market, not just what already spiked.

    python market_digest.py            # refresh the catalyst list
    python market_digest.py --show     # print what is held

The per-spike briefs answer "why did this move", which can only be asked after
something moved, and only covers tokens that tripped our filter. A token can run
+78% without spiking and never appear. This is the other half: dated, scheduled
events across the market -- unlocks, listings, mainnets, TGEs -- which stay
useful until they happen rather than going stale in an afternoon.

Written for the page's Catalysts tab. Cheap enough to run daily: one research
pass, not one per token.
"""

from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import argparse
import json
import re
import subprocess
from datetime import date, timedelta
from pathlib import Path

from vss.config import DATA_DIR

HERE = Path(__file__).resolve().parent
PROMPT = HERE / "news/CATALYST_PROMPT.md"
OUT = DATA_DIR / "news/catalysts.json"
TYPES = {"unlock", "listing", "mainnet", "tge", "airdrop", "upgrade",
         "governance", "macro"}


def extract_json(text: str) -> dict | None:
    """The model is asked for bare JSON but may fence it; accept either."""
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    blob = m.group(1) if m else None
    if blob is None:
        i, j = text.find("{"), text.rfind("}")
        blob = text[i:j + 1] if i >= 0 and j > i else None
    if not blob:
        return None
    try:
        return json.loads(blob)
    except ValueError:
        return None


def clean(d: dict, today: date) -> dict:
    """Drop anything undated, past, sourceless or of an unknown type -- the
    whole point is that a catalyst is checkable and still ahead."""
    keep, dropped = [], {"past": 0, "nodate": 0, "nourl": 0, "badtype": 0}
    for it in d.get("items", []):
        w = str(it.get("when", ""))[:10]
        try:
            when = date.fromisoformat(w)
        except ValueError:
            dropped["nodate"] += 1
            continue
        if when < today:
            dropped["past"] += 1
            continue
        if not str(it.get("url", "")).startswith("http"):
            dropped["nourl"] += 1
            continue
        if it.get("type") not in TYPES:
            dropped["badtype"] += 1
            continue
        keep.append({"when": w, "coin": (it.get("coin") or "").upper()[:12],
                     "type": it["type"], "what": it.get("what", ""),
                     "url": it["url"],
                     "confidence": it.get("confidence", "probable")})
    keep.sort(key=lambda x: (x["when"], x["coin"]))
    return {"generated": today.isoformat(), "items": keep, "dropped": dropped}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--show", action="store_true")
    ap.add_argument("--model", default="claude-sonnet-5")
    a = ap.parse_args()
    OUT.parent.mkdir(parents=True, exist_ok=True)

    if a.show:
        if not OUT.exists():
            print("  nothing held")
            return 1
        d = json.loads(OUT.read_text())
        print(f"  generated {d['generated']}, {len(d['items'])} catalysts")
        for it in d["items"]:
            print(f"  {it['when']}  {it['coin']:<10}{it['type']:<11}"
                  f"{it['what'][:70]}")
        return 0

    today = date.today()
    prompt = PROMPT.read_text().replace("{{TODAY}}", today.isoformat())
    print(f"  researching catalysts for {today} .. "
          f"{today + timedelta(days=14)} ...", flush=True)
    out = subprocess.run(
        ["claude", "-p", prompt, "--model", a.model,
         "--allowed-tools", "WebSearch", "WebFetch"],
        capture_output=True, text=True, timeout=1800)
    if out.returncode != 0 or not out.stdout.strip():
        print(f"  failed: {out.stderr[:300]}")
        return 1
    raw = extract_json(out.stdout)
    if not raw:
        print("  no JSON in the reply")
        print(out.stdout[:400])
        return 1
    d = clean(raw, today)
    OUT.write_text(json.dumps(d, indent=1))
    print(f"  kept {len(d['items'])} catalysts; dropped {d['dropped']}")
    for it in d["items"][:12]:
        print(f"    {it['when']}  {it['coin']:<10}{it['type']:<11}{it['what'][:60]}")
    print(f"  -> {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
