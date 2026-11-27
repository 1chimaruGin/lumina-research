#!/bin/bash
cd /home/kyi/LuminaV2/market-intel
for E in 2026-09-12 2026-09-11 2026-09-10 2026-09-09 2026-09-08 2026-09-07 2026-09-06; do
  ./.venv/bin/python weekly_spikes.py --days 1 --thr 100 --min-qv 500000 \
    --top 5 --end "$E" --no-candles --out "d_${E}" >> logs/daily_week.log 2>&1
  echo "done $E"
done
