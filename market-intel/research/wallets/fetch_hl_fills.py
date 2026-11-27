#!/usr/bin/env python3
"""
§4.41 Fetch fills (2026-05-01 -> 2026-11-15) for a random sample of 1,500 Hyperliquid leaderboard wallets
(account >= $10k, all-time volume >= $1M, seed 0). Paced at 2.5 s/call; resumable (out/hl_fills/<addr>.parquet).
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))

import json, time, urllib.request

import numpy as np
import pandas as pd

from vss.config import OUT_DIR

T0, T1 = 1777593600000, 1794787200000          # 2026-05-01, 2026-11-15
DIR = OUT_DIR / "hl_fills"; DIR.mkdir(exist_ok=True)
MAXF = 20_000


def post(body):
    for a in range(6):
        try:
            req = urllib.request.Request("https://api.hyperliquid.xyz/info", data=json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json", "User-Agent": "research-client"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read())
        except Exception:
            time.sleep(10*(a + 1))
    return None


def sample() -> list[str]:
    rows = json.load(open(OUT_DIR / "hl_leaderboard_20261116.json"))["leaderboardRows"]
    def w(r, k): return {a: b for a, b in r["windowPerformances"]}[k]
    ok = [r["ethAddress"] for r in rows if float(r["accountValue"]) >= 1e4 and float(w(r, "allTime")["vlm"]) >= 1e6]
    rng = np.random.default_rng(0)
    return sorted(rng.choice(sorted(ok), size=min(1500, len(ok)), replace=False).tolist()), len(ok)


def fetch(addr):
    f = DIR / f"{addr}.parquet"
    if f.exists():
        return
    out, t, trunc = [], T0, False
    while True:
        x = post({"type": "userFillsByTime", "user": addr, "startTime": t, "endTime": T1, "aggregateByTime": True})
        time.sleep(2.5)
        if x is None:
            return                                   # retry on the next run
        out += x
        if len(out) > MAXF:
            trunc = True; break
        if len(x) < 2000:
            break
        t = max(r["time"] for r in x) + 1
    d = pd.DataFrame(out)
    if len(d):
        for c in ("px", "sz", "closedPnl", "fee", "startPosition"):
            d[c] = pd.to_numeric(d[c], errors="coerce")
        d = d[["coin", "px", "sz", "side", "time", "startPosition", "dir", "closedPnl", "fee", "crossed"]]
    d["addr"] = addr; d["truncated"] = trunc
    d.to_parquet(f, index=False)


def main():
    S, n = sample()
    print(f"{n:,} eligible wallets; sampling {len(S)}", flush=True)
    for i, a in enumerate(S):
        fetch(a)
        if i % 50 == 0:
            print(f"  {i}/{len(S)}", flush=True)
    print("done", flush=True)


if __name__ == "__main__":
    main()
