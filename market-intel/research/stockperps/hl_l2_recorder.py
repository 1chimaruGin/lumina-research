#!/usr/bin/env python3
"""
§4.66 data: Hyperliquid l2Book (top 5 levels, <= 1 sample/s per coin) and trades for 20 thin markets.
No trading. Writes hourly parquet files to data/hl_mm/{books,trades}/YYYY-MM-DD/HH.parquet.

    nohup .venv/bin/python research/stockperps/hl_l2_recorder.py > logs/hl_l2_recorder.log 2>&1 &
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
import asyncio, json, time
from datetime import datetime, timezone
import pandas as pd
import websockets
from vss.config import DATA_DIR

COINS = ["xyz:KIOXIA", "xyz:NBIS", "xyz:CRCL", "xyz:SPCX", "xyz:SILVER", "xyz:BRENTOIL", "xyz:RKLB", "xyz:SNDK", "xyz:SKHX", "xyz:MU",
         "xyz:INTC", "xyz:MSTR", "xyz:HOOD", "xyz:ORCL", "xyz:COPPER", "xyz:PURRDAT", "xyz:STRC", "xyz:BOT", "xyz:SHAZ", "CASHCAT"]
OUT = DATA_DIR / "hl_mm"
books, trades, last_book = [], [], {}


def flush():
    global books, trades
    now = datetime.now(timezone.utc); d, h = now.strftime("%Y-%m-%d"), now.strftime("%H%M%S")
    for name, rows in (("books", books), ("trades", trades)):
        if rows:
            p = OUT / name / d; p.mkdir(parents=True, exist_ok=True)
            pd.DataFrame(rows).to_parquet(p / f"{h}.parquet", index=False)
    print(f"{now:%F %T} flushed {len(books)} book rows, {len(trades)} trades", flush=True)
    books, trades = [], []


async def run():
    while True:
        try:
            async with websockets.connect("wss://api.hyperliquid.xyz/ws", ping_interval=20, max_size=2**23) as ws:
                for c in COINS:
                    await ws.send(json.dumps({"method": "subscribe", "subscription": {"type": "l2Book", "coin": c}}))
                    await ws.send(json.dumps({"method": "subscribe", "subscription": {"type": "trades", "coin": c}}))
                    await asyncio.sleep(0.05)
                next_flush = time.time() + 3600 - time.time() % 3600
                async for msg in ws:
                    m = json.loads(msg); ch = m.get("channel"); d = m.get("data")
                    if ch == "l2Book":
                        c, t = d["coin"], int(d["time"])
                        if t - last_book.get(c, 0) >= 1000:
                            last_book[c] = t
                            bids, asks = d["levels"][0][:5], d["levels"][1][:5]
                            row = {"ts": t, "coin": c, "recv": int(time.time()*1000)}
                            for side, lv in (("b", bids), ("a", asks)):
                                for i, l in enumerate(lv):
                                    row[f"{side}{i}_px"] = float(l["px"]); row[f"{side}{i}_sz"] = float(l["sz"])
                            books.append(row)
                    elif ch == "trades":
                        for x in d:
                            trades.append({"ts": int(x["time"]), "coin": x["coin"], "side": x["side"], "px": float(x["px"]), "sz": float(x["sz"]),
                                           "tid": x.get("tid"), "recv": int(time.time()*1000)})
                    if time.time() >= next_flush:
                        flush(); next_flush += 3600
        except Exception as e:
            print(f"{datetime.now(timezone.utc):%F %T} websocket error: {str(e)[:120]}; reconnecting in 15 s", flush=True)
            flush(); await asyncio.sleep(15)


if __name__ == "__main__":
    asyncio.run(run())
