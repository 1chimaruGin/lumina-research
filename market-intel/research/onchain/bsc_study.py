#!/usr/bin/env python3
"""
On-chain coordination on BSC — the slice Blockscout could not reach.

    python bsc_study.py --cases 200 --controls 400 --window 7

Every previous on-chain result came from Blockscout, which has no public BSC
instance. That left 193 of our tokens — and most of the small, thin, easily
coordinated ones — completely untested. BSC is where the wallets that move a
$20M-cap coin actually live, so this is not a coverage footnote; it is the part
of the hypothesis that was never measured.

Alchemy's free tier caps `eth_getLogs` at a 10-block range (useless: a 7-day
window is ~1.3M blocks), but `alchemy_getAssetTransfers` has no range cap,
paginates, and carries block timestamps. That is the route used here.

The design is the same case/control test as onchain_study.py so the two are
comparable: features are computed on a window that ENDS at the spike, cases are
spike-days that went on to pump, controls are spike-days that did not, and the
controls are drawn from the SAME days as the cases so a market-wide regime
cannot masquerade as a wallet signal.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

import aiohttp
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from vss import chain, onchain                             # noqa: E402
from vss.config import OUT_DIR                             # noqa: E402

ap = argparse.ArgumentParser(description=__doc__,
                             formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("--pump", type=float, default=2.0)
ap.add_argument("--cases", type=int, default=200)
ap.add_argument("--controls", type=int, default=400)
ap.add_argument("--window", type=float, default=7.0)
ap.add_argument("--concurrency", type=int, default=4)
ap.add_argument("--chain", default="binance-smart-chain")
ap.add_argument("--out", default="bsc_study.csv")
a = ap.parse_args()

if not chain.alchemy_key():
    sys.exit("no ALCHEMY_API_KEY in .env")

reach = {s: v for s, v in chain.alchemy_reachable(chain.load_contracts()).items()
         if v[0] == a.chain}
ev = pd.read_csv("out/daily_cohorts.csv", parse_dates=["day"])
ev["base"] = ev.symbol.str.replace("USDT", "", regex=False)
ev = ev[ev.base.isin(reach)]
ev["win"] = (ev["mult"] >= a.pump).astype(int)
print(f"{len(ev):,} spike-days on {a.chain} ({ev.symbol.nunique()} coins, "
      f"{int(ev.win.sum())} winners at >={a.pump:g}x)")
if ev.win.sum() < 20:
    sys.exit("too few winners to test")

cases = ev[ev.win == 1].sample(min(a.cases, int(ev.win.sum())), random_state=7)
pool = ev[(ev.win == 0) & (ev["day"].isin(cases["day"]))]
if len(pool) < a.controls:
    pool = ev[ev.win == 0]
ctrl = pool.sample(min(a.controls, len(pool)), random_state=7)
sample = pd.concat([cases, ctrl]).sample(frac=1.0, random_state=3)
print(f"fetching {len(sample)} windows of {a.window:g}d "
      f"({len(cases)} cases / {len(ctrl)} controls) via Alchemy\n")


async def main():
    al = chain.Alchemy(concurrency=a.concurrency)
    rows, done = [], 0
    conn = aiohttp.TCPConnector(limit=a.concurrency * 2)
    async with aiohttp.ClientSession(connector=conn) as s:
        recs = sample.to_dict("records")

        async def one(r):
            plat, addr = reach[r["base"]]
            df = await chain.alchemy_window(al, s, plat, addr,
                                            int(r["ts"]), a.window)
            f = onchain.features(df, a.window)
            if f:
                rows.append({"symbol": r["symbol"], "ts": r["ts"],
                             "win": r["win"], "mult": r["mult"],
                             "day": r["day"], "chain": plat, **f})

        B = a.concurrency * 2
        for i in range(0, len(recs), B):
            await asyncio.gather(*(one(r) for r in recs[i:i + B]))
            done = min(i + B, len(recs))
            if (i // B) % 5 == 0 or done == len(recs):
                print(f"  {done}/{len(recs)} windows, {len(rows)} usable, "
                      f"calls={al.stats['calls']} err={al.stats['errors']} "
                      f"429={al.stats['rate_limited']}", flush=True)
                # write as we go — a long fetch must survive being interrupted
                if rows:
                    pd.DataFrame(rows).to_csv(OUT_DIR / a.out, index=False)
    return rows


rows = asyncio.run(main())
if not rows:
    sys.exit("no usable windows — check contract coverage")
m = pd.DataFrame(rows)
m.to_csv(OUT_DIR / a.out, index=False)
print(f"\n{len(m)} windows with features ({int(m.win.sum())} cases, "
      f"{m.symbol.nunique()} coins)\n")

cols = [c for c in m.columns if c.startswith("oc_")]
out = []
for c in cols:
    x, y = m.loc[m.win == 1, c].dropna(), m.loc[m.win == 0, c].dropna()
    if len(x) < 15 or len(y) < 15:
        continue
    se = np.sqrt(x.var(ddof=1) / len(x) + y.var(ddof=1) / len(y))
    out.append({"feature": c, "winners": x.median(), "losers": y.median(),
                "t": (x.mean() - y.mean()) / se if se > 0 else np.nan,
                "n_win": len(x), "n_lose": len(y),
                "note": onchain.FEATURE_NOTES.get(c, "")})
if not out:
    sys.exit("no feature had enough non-null values on both sides")
r = pd.DataFrame(out).sort_values("t", key=abs, ascending=False)
print(r.to_string(index=False, float_format=lambda v: f"{v:,.4f}"))

# Multiple comparisons: ~19 features tested, so |t|>=2 alone is not a finding.
k = len(r)
bar = 2.0 + (0.5 if k > 10 else 0.0)
hits = r[r["t"].abs() >= bar]
print(f"\n{k} features tested -> bar |t| >= {bar:.1f} after multiplicity")
print(f"{len(hits)} clear{'' if len(hits)==1 else ''}: "
      f"{', '.join(hits.feature) if len(hits) else 'NONE'}")
print(f"-> {OUT_DIR / a.out}")
