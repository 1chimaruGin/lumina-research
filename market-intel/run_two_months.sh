#!/bin/bash
cd /home/kyi/LuminaV2/market-intel
for E in 2026-09-11 2026-09-04 2026-08-28 2026-08-21 2026-08-14 2026-08-07 2026-07-31 2026-07-24 2026-07-17; do
  ./.venv/bin/python weekly_spikes.py --days 7 --thr 100 --min-qv 500000 \
    --top 10 --end "$E" --no-candles --out "m2_${E}" >> logs/two_months.log 2>&1
  echo "done $E"
done
