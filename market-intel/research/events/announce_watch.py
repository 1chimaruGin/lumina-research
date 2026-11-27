#!/usr/bin/env python3
"""
§4.55 Announcement detection-latency watcher. Polls the public Binance CMS list (all catalogs, newest 3) and the
Upbit trade-notice list (newest 5), each every 10 s offset by 5 s. No trading. Appends one JSON line per new notice
to out/announce_watch.jsonl: venue, id, title, catalog, published_ms, first_seen_ms, and the poll interval.

    nohup .venv/bin/python research/events/announce_watch.py > logs/announce_watch.log 2>&1 &
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
import json, time
from datetime import datetime, timezone
import requests
from vss.config import OUT_DIR

OUT = OUT_DIR / "announce_watch.jsonl"
BIN = "https://www.binance.com/bapi/composite/v1/public/cms/article/list/query"
UPB = "https://api-manager.upbit.com/api/v1/announcements"
POLL = 10.0


def now_ms():
    return int(time.time()*1000)


def poll_binance(s):
    r = s.get(BIN, params={"type": 1, "pageNo": 1, "pageSize": 3}, timeout=8)
    if r.status_code != 200:
        return None, r.status_code
    out = []
    for c in r.json()["data"]["catalogs"]:
        for a in c.get("articles") or []:
            out.append({"venue": "binance", "id": str(a["code"]), "title": a["title"], "catalog": c["catalogName"], "published_ms": int(a["releaseDate"])})
    return out, 200


def poll_upbit(s):
    r = s.get(UPB, params={"os": "web", "page": 1, "per_page": 5, "category": "trade"}, timeout=8)
    if r.status_code != 200:
        return None, r.status_code
    out = []
    for n in r.json()["data"]["notices"]:
        out.append({"venue": "upbit", "id": str(n["id"]), "title": n["title"], "catalog": n["category"],
                    "published_ms": int(datetime.fromisoformat(n["first_listed_at"]).timestamp()*1000)})
    return out, 200


def main():
    s = requests.Session(); s.headers.update({"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
    seen, first = set(), {"binance": True, "upbit": True}
    if OUT.exists():
        for line in OUT.read_text().splitlines():
            try:
                r = json.loads(line); seen.add((r["venue"], r["id"]))
            except Exception:
                pass
    backoff = {"binance": 0.0, "upbit": 0.0}
    last_ok = {"binance": None, "upbit": None}        # a gap > 30 s before a detection (sleep, backoff) makes its delay unusable
    t_next = {"binance": time.time(), "upbit": time.time() + POLL/2}
    while True:
        v = min(t_next, key=t_next.get)
        time.sleep(max(0.0, t_next[v] - time.time()))
        t0 = now_ms()
        try:
            items, code = (poll_binance if v == "binance" else poll_upbit)(s)
        except Exception as e:
            items, code = None, str(e)[:60]
        t1 = now_ms()
        if items is None:
            backoff[v] = min(600.0, max(30.0, backoff[v]*2))
            print(f"{datetime.now(timezone.utc):%F %T} {v} poll failed ({code}); backing off {backoff[v]:.0f}s", flush=True)
            t_next[v] = time.time() + backoff[v]; continue
        backoff[v] = 0.0
        new = [i for i in items if (v, i["id"]) not in seen]
        for i in new:
            seen.add((v, i["id"]))
            if first[v]:
                continue                                 # the backlog at start-up is not a detection
            i.update({"first_seen_ms": t1, "request_ms": t0, "poll_s": POLL, "delay_s": (t1 - i["published_ms"])/1000,
                      "prev_ok_ms": last_ok[v], "valid": bool(last_ok[v] and t1 - last_ok[v] <= 30_000)})
            with OUT.open("a") as f:
                f.write(json.dumps(i, ensure_ascii=False) + "\n")
            print(f"{datetime.now(timezone.utc):%F %T} NEW {v} delay {i['delay_s']:+.1f}s  {i['title'][:90]}", flush=True)
        first[v] = False; last_ok[v] = t1
        t_next[v] = time.time() + POLL


if __name__ == "__main__":
    main()
