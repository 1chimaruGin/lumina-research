#!/usr/bin/env python3
"""
The day's verified token news — the whole market, majors included.

    python news_daily.py                # fetch, corroborate, verify, store
    python news_daily.py --show

Two stages, because they are good at different things.

BRAVE does the breadth: a dozen queries covering majors, the market generally,
and whatever our own bars say is actually moving today. It returns dated results
with a source domain, cheaply, which is what a search API is for.

CLAUDE does the judgement: which of these are real, which are the same story
told four times, and which are press releases wearing a news headline. That pass
runs through the CLI on the Max plan rather than the API, so it costs no extra
billing.

"Verified" here has a specific meaning and it is mechanical, not vibes:
  - corroboration  how many INDEPENDENT domains carry the story
  - tier           established outlet vs aggregator vs unknown
  - recency        how old the freshest copy is
A single-source story from an unknown domain is kept but marked, never dropped
silently and never presented as fact.
"""

from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import argparse
import json
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import date
from difflib import SequenceMatcher
from pathlib import Path

from vss.config import DATA_DIR

HERE = Path(__file__).resolve().parent
OUT = DATA_DIR / "news/daily.json"
BRAVE = "https://api.search.brave.com/res/v1/news/search"

# established crypto/finance desks; everything else is tier 3 until it earns more
TIER2 = {"theblock.co", "coindesk.com", "decrypt.co", "cointelegraph.com",
         "reuters.com", "bloomberg.com", "ft.com", "wsj.com", "cnbc.com",
         "theblockcrypto.com", "dlnews.com", "blockworks.co", "protos.com",
         "cryptoslate.com", "axios.com"}
QUERIES = [
    "crypto market news today", "bitcoin news", "ethereum news",
    "altcoin news today", "crypto exchange listing announcement",
    "token unlock news", "defi protocol news", "crypto hack exploit today",
    "solana ecosystem news", "crypto regulation news",
]


def key() -> str:
    for line in (HERE / ".env").read_text().splitlines():
        if line.startswith("BRAVE_API_KEY="):
            return line.split("=", 1)[1].strip()
    raise SystemExit("BRAVE_API_KEY missing from market-intel/.env")


def brave(q: str, k: str, count: int = 12, freshness: str = "pd") -> list[dict]:
    url = f"{BRAVE}?" + urllib.parse.urlencode(
        {"q": q, "count": count, "freshness": freshness})
    req = urllib.request.Request(url, headers={
        "Accept": "application/json", "X-Subscription-Token": k})
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            d = json.load(r)
    except Exception as e:                                      # noqa: BLE001
        print(f"    {q!r}: {type(e).__name__}", flush=True)
        return []
    out = []
    for x in d.get("results", []) or []:
        dom = ((x.get("meta_url") or {}).get("netloc") or "").lower()
        out.append({"title": (x.get("title") or "").strip(),
                    "url": x.get("url", ""), "domain": dom.replace("www.", ""),
                    "age": x.get("age", ""), "desc": (x.get("description") or "")[:400],
                    "query": q})
    return out


def norm(t: str) -> str:
    t = re.sub(r"[^a-z0-9 ]", " ", t.lower())
    return " ".join(w for w in t.split() if len(w) > 2)


def cluster(items: list[dict], thresh: float = 0.55) -> list[dict]:
    """Same story from several outlets is ONE story with corroboration, not
    four headlines. Similarity on normalised titles is crude but does not need
    a model and cannot hallucinate a match."""
    groups: list[dict] = []
    for it in items:
        n = norm(it["title"])
        if not n:
            continue
        for g in groups:
            if SequenceMatcher(None, n, g["_norm"]).ratio() >= thresh:
                g["items"].append(it)
                break
        else:
            groups.append({"_norm": n, "items": [it]})
    out = []
    for g in groups:
        doms = {i["domain"] for i in g["items"] if i["domain"]}
        best = min(g["items"], key=lambda i: (i["domain"] not in TIER2, len(i["title"])))
        out.append({"title": best["title"], "url": best["url"],
                    "domains": sorted(doms), "n_sources": len(doms),
                    "tier2": sorted(doms & TIER2), "age": best["age"],
                    "desc": best["desc"]})
    out.sort(key=lambda g: (-len(g["tier2"]), -g["n_sources"]))
    return out


def live_movers(n: int = 6) -> list[str]:
    """Seed queries from what our OWN bars say is moving -- the point is to
    cover the token world, and the market decides what matters today."""
    try:
        with urllib.request.urlopen(
                "http://localhost:8080/api/movers?hours=24", timeout=90) as r:
            rows = json.load(r).get("rows", [])
    except Exception:                                           # noqa: BLE001
        return []
    top = rows[:n] + rows[-2:] if len(rows) > n else rows
    return [f"{x['coin']} crypto token" for x in top if x.get("coin")]


def verify(clusters: list[dict], model: str) -> dict | None:
    """Claude reads the shortlist and decides what is real and what matters."""
    lines = []
    for i, c in enumerate(clusters[:40], 1):
        lines.append(f"{i}. {c['title']}\n   sources: {', '.join(c['domains'][:6])}"
                     f" ({c['n_sources']}){'  [established: ' + ', '.join(c['tier2']) + ']' if c['tier2'] else ''}"
                     f"\n   age: {c['age']}  url: {c['url']}\n   {c['desc'][:220]}")
    prompt = f"""Below are {len(lines)} clustered crypto news stories from the last day,
already grouped so the same story from several outlets appears once, with the
count of independent domains carrying it.

Pick the **10 to 15 that actually matter to someone trading tokens today** and
write each as one tight line. Today is {date.today().isoformat()}.

Rules:
- A story carried by ONE unknown domain is probably a press release. Keep it
  only if it is genuinely significant, and mark it `single-source`.
- Drop price-prediction pieces, "poised to rally", sponsored posts, and
  anything that is an advertisement for a product.
- Prefer: exploits, listings/delistings, regulatory decisions, large protocol
  changes, unlocks, exchange or custodian incidents, major partnerships.
- Cover the market broadly, not five Bitcoin stories.
- Do NOT invent anything. Use only what is below.

Output JSON only, no prose, no fences:
{{"generated":"{date.today().isoformat()}","items":[
  {{"headline":"...","why":"one clause on why it matters","coins":["BTC"],
    "sources":["theblock.co"],"n_sources":3,"url":"https://...",
    "confidence":"verified|single-source"}}]}}

Stories:
{chr(10).join(lines)}
"""
    out = subprocess.run(["claude", "-p", prompt, "--model", model],
                         capture_output=True, text=True, timeout=900)
    if out.returncode != 0 or not out.stdout.strip():
        print(f"  verify failed: {out.stderr[:200]}")
        return None
    t = out.stdout
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", t, re.S)
    blob = m.group(1) if m else t[t.find("{"): t.rfind("}") + 1]
    try:
        return json.loads(blob)
    except ValueError:
        print("  verify returned no JSON")
        return None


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
        print(f"  {d['generated']}: {len(d['items'])} stories")
        for it in d["items"]:
            print(f"  [{it.get('confidence','?'):<13}] {it['headline'][:78]}")
        return 0

    k = key()
    qs = QUERIES + live_movers()
    print(f"  {len(qs)} queries via Brave ...", flush=True)
    raw: list[dict] = []
    for q in qs:
        r = brave(q, k)
        raw += r
        print(f"    {q[:38]:<40} {len(r):>3}", flush=True)
        time.sleep(1.1)                       # free tier is ~1 req/s
    seen, uniq = set(), []
    for it in raw:
        if it["url"] and it["url"] not in seen:
            seen.add(it["url"])
            uniq.append(it)
    cl = cluster(uniq)
    print(f"\n  {len(raw)} results -> {len(uniq)} unique -> {len(cl)} stories")
    print(f"  {sum(1 for c in cl if c['tier2'])} carried by an established desk, "
          f"{sum(1 for c in cl if c['n_sources'] >= 3)} by 3+ domains")

    d = verify(cl, a.model)
    if not d:
        return 1
    d["fetched"] = len(uniq)
    d["clusters"] = len(cl)
    OUT.write_text(json.dumps(d, indent=1))
    print(f"\n  kept {len(d.get('items', []))} stories")
    for it in d.get("items", [])[:10]:
        print(f"    [{it.get('confidence','?'):<13}] {it['headline'][:74]}")
    print(f"  -> {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
