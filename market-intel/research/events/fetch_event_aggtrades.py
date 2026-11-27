#!/usr/bin/env python3
"""§4.45: download Binance USDT-M daily aggTrades archives (data.binance.vision) for announcement event days not on disk.
Saves out/ann_aggtrades/<SYM>/<YYYY-MM-DD>.parquet (price, transact_time, is_buyer_maker)."""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
import io, time, urllib.request, zipfile
import pandas as pd
from vss.config import DATA_DIR, OUT_DIR

DST = OUT_DIR / "ann_aggtrades"


def main():
    X = pd.read_parquet(OUT_DIR / "announcement_events.parquet")
    need = set()
    for r in X.itertuples():
        d0 = pd.to_datetime(r.pub, unit="ms").normalize()
        for d in (d0, d0 + pd.Timedelta(days=1)):
            ds = d.strftime("%Y-%m-%d")
            if not (DATA_DIR / "aggtrades/um" / r.symbol / f"{ds}.parquet").exists():
                need.add((r.symbol, ds))
    print(f"{len(need)} symbol-days to fetch", flush=True)
    for i, (s, ds) in enumerate(sorted(need)):
        f = DST / s / f"{ds}.parquet"
        if f.exists():
            continue
        url = f"https://data.binance.vision/data/futures/um/daily/aggTrades/{s}/{s}-aggTrades-{ds}.zip"
        for a in range(4):
            try:
                raw = urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "research-client"}), timeout=120).read(); break
            except Exception as e:
                raw = None
                if "404" in str(e):
                    break
                time.sleep(5*(a + 1))
        if raw is None:
            print(f"  missing {s} {ds}", flush=True); continue
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            with z.open(z.namelist()[0]) as fh:
                head = fh.read(200).decode(errors="ignore"); fh.close()
            with z.open(z.namelist()[0]) as fh:
                d = pd.read_csv(fh, header=0 if head.startswith("agg") else None)
        if not str(d.columns[0]).startswith("agg"):
            d.columns = ["agg_trade_id", "price", "quantity", "first_trade_id", "last_trade_id", "transact_time", "is_buyer_maker"]
        d = d[["price", "transact_time", "is_buyer_maker"]]
        d["is_buyer_maker"] = d.is_buyer_maker.astype(str).str.lower().eq("true")
        f.parent.mkdir(parents=True, exist_ok=True); d.to_parquet(f, index=False)
        if i % 10 == 0:
            print(f"  {i}/{len(need)}", flush=True)
        time.sleep(0.3)
    print("done", flush=True)


if __name__ == "__main__":
    main()
