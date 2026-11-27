#!/usr/bin/env python3
"""
Does on-chain wallet behaviour before a spike separate the coins that pump?

    python onchain_study.py --pump 2 --cases 150 --controls 300 --window 7

Case-control on the pre-spike transfer window. Controls are drawn from the SAME
days as the cases, so nothing can be won by the market being better on some
dates. The window ENDS at the spike bar, so no feature can see the outcome.

Only tokens Blockscout can serve are testable (no public BSC/Solana instance).
"""
import argparse, asyncio, sys
from pathlib import Path
import aiohttp, numpy as np, pandas as pd
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from vss import chain, onchain
from vss.config import OUT_DIR

ap = argparse.ArgumentParser()
ap.add_argument("--pump", type=float, default=2.0)
ap.add_argument("--cases", type=int, default=150)
ap.add_argument("--controls", type=int, default=300)
ap.add_argument("--window", type=float, default=7.0, help="days before the spike")
ap.add_argument("--concurrency", type=int, default=3)
a = ap.parse_args()

reach = chain.reachable(chain.load_contracts())
ev = pd.read_csv("out/daily_cohorts.csv", parse_dates=["day"])
ev["base"] = ev.symbol.str.replace("USDT", "", regex=False)
ev = ev[ev.base.isin(reach)]
ev["win"] = (ev["mult"] >= a.pump).astype(int)
print(f"{len(ev):,} spike-days on Blockscout-reachable tokens "
      f"({ev.symbol.nunique()} coins, {ev.win.sum()} winners)")

cases = ev[ev.win == 1].sample(min(a.cases, int(ev.win.sum())), random_state=7)
pool = ev[(ev.win == 0) & (ev["day"].isin(cases["day"]))]
if len(pool) < a.controls:
    pool = ev[ev.win == 0]
ctrl = pool.sample(min(a.controls, len(pool)), random_state=7)
sample = pd.concat([cases, ctrl])
print(f"fetching {len(sample)} windows of {a.window:g}d "
      f"({len(cases)} cases / {len(ctrl)} controls)")

async def main():
    bs = chain.Blockscout(concurrency=a.concurrency)
    rows = []
    conn = aiohttp.TCPConnector(limit=a.concurrency * 2)
    async with aiohttp.ClientSession(connector=conn) as s:
        recs = sample.to_dict("records")
        for i in range(0, len(recs), 8):
            async def one(r):
                plat, addr = reach[r["base"]]
                df = await chain.window_transfers(bs, s, plat, addr,
                                                  int(r["ts"]), a.window)
                f = onchain.features(df, a.window)
                if f:
                    rows.append({"symbol": r["symbol"], "ts": r["ts"],
                                 "win": r["win"], "mult": r["mult"],
                                 "day": r["day"], "chain": plat, **f})
            await asyncio.gather(*(one(r) for r in recs[i:i + 8]))
            if (i // 8) % 5 == 0:
                print(f"  {min(i+8,len(recs))}/{len(recs)} windows, "
                      f"{len(rows)} usable, calls={bs.stats['calls']}", flush=True)
    return rows

rows = asyncio.run(main())
if not rows:
    sys.exit("no usable windows")
m = pd.DataFrame(rows)
m.to_csv(OUT_DIR / "onchain_study.csv", index=False)
print(f"\n{len(m)} windows with features ({m.win.sum()} cases, "
      f"{m.symbol.nunique()} coins)\n")

cols = [c for c in m.columns if c.startswith("oc_")]
out = []
for c in cols:
    x, y = m.loc[m.win == 1, c].dropna(), m.loc[m.win == 0, c].dropna()
    if len(x) < 15 or len(y) < 15: continue
    se = np.sqrt(x.var(ddof=1)/len(x) + y.var(ddof=1)/len(y))
    out.append({"feature": c, "winners": x.median(), "losers": y.median(),
                "t": (x.mean()-y.mean())/se if se > 0 else np.nan,
                "note": onchain.FEATURE_NOTES.get(c, "")})
r = pd.DataFrame(out).sort_values("t", key=abs, ascending=False)
print(r.to_string(index=False, float_format=lambda v: f"{v:,.4f}"))
print(f"\n|t| >= 2 is the bar. cases={m.win.sum()} controls={(1-m.win).sum()}")
print(f"-> {OUT_DIR/'onchain_study.csv'}")
