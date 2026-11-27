# The data lake

One DuckDB catalog (`data/lake.duckdb`) over the parquet files we already have.
Nothing is copied: DuckDB reads the files in place, so there is no loading step,
no server, and no second copy of 63 GB to keep in sync.

```bash
python lake.py build            # (re)create the views — safe to run any time
python lake.py tables           # what is in it, with row counts
python lake.py sql "select venue, count(*) n from klines group by 1"
```

```python
from lake import connect
con = connect()
df = con.execute("select * from klines where venue='binance' and symbol='DOGEUSDT' "
                 "and ts between ? and ?", [a, b]).df()
```

## Why DuckDB and not ClickHouse

Measured on this machine, on this data:

| Query | pandas / pyarrow | DuckDB |
|---|---|---|
| One symbol, 30 days of 1-minute bars | 0.04 s | 0.00 s |
| Every symbol, one day | 3.2 s | 0.37 s |
| 7-day volume-ratio scan, every symbol (what the spike scan does) | ~3 min (app loop) | **1.0 s** |
| 200 trade-days, buy/sell dollars per symbol | — | 0.18 s |
| Row count over all 442M Binance candles | — | 0.02 s |

ClickHouse is the better engine at a much larger scale or with many concurrent
writers. Here it would mean running a server, hours of loading, and ~15 GB more
disk to beat numbers that are already in the "instant" range. If we ever outgrow
this — several TB, or a team hitting it at once — the parquet files are the
source of truth and can be loaded into ClickHouse then, unchanged.

## What is in it

| View | What | Rows |
|---|---|---|
| `klines` | 1-minute bars, all five exchanges (union of the views below) | 593M |
| `klines_binance`, `klines_binance_spot`, `klines_bybit`, `klines_okx`, `klines_aster`, `klines_hyperliquid` | per exchange | — |
| `aggtrades` | every Binance trade, with side and dollar size | 985M |
| `metrics` | Binance 5-minute open interest and long/short ratios | 87M |
| `funding` | Binance funding rates | 416K |
| `book_archive` | Binance order-book depth archive | 101M |
| `research_snapshots` | live: open interest, funding, mark/index, every exchange, every minute | grows |
| `research_liquidations` | live: forced liquidations, Binance/Bybit/OKX/Aster | grows |
| `research_books` | live: order book around each spike | after the first spike |
| `research_trades` | live: trades on other exchanges around each spike | after the first spike |
| `spike_features`, `spike_features_100x` | the feature tables the model is trained on | 8.9K / 4.1K |
| `whale_minute` | trade-level anatomy of each spike minute | 4.1K |
| `live.spikes` | the paper-trading app's spikes, calls and outcomes | grows |

The symbol and exchange are not stored inside the kline files — they are in the
path — so the views pull them out of `filename`. Filters on `ts` still use
parquet row-group statistics, so a one-symbol slice stays a few milliseconds.

## Disk

The archive is stored zstd-compressed (`tools_compress.py`), which took it from
63 GB to 44 GB with the same rows: trades 30 -> 18 GB, candles 27 -> 21 GB,
metrics 4.9 -> 3.7 GB, books 1.7 -> 1.3 GB. Files are streamed in batches, written
to a temporary file and checked for the same row count before replacing the
original, so an interrupted run loses nothing. Re-running it skips files that are
already zstd. Stop the live app before compressing `klines` — it writes there.

Tokenized stocks, ETFs, commodities and forex are out of the universe
(`tools_purge_noncrypto.py`, and the listing rules in `live/venues.py`); removing
the ones already collected freed another 0.7 GB.

## Housekeeping (runs nightly inside the app)

- `tools_compact_research.py` merges the app's 10-minute research parts into one
  file per exchange per day. Small files are safe for a process that must not
  lose data on a crash, and slow to read a month later.
- `lake.py build` re-runs so new datasets (the first spike's books and trades)
  get their views.
