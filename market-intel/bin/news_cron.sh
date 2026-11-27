#!/usr/bin/env bash
# Keep the news section current.  bin/news_cron.sh {feed|news|catalysts}
#
# The section went stale because nothing was scheduled: news_fetch.py ran once
# at the initial crawl and never again, so "Events" served a three-day-old
# snapshot. Each job below is independent and safe to re-run.
#
#   feed       exchange announcements        every 2h
#   news       Brave + verification pass     08:05 and 20:05 JST
#   catalysts  dated forward events          07:20 JST
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"
PY="$REPO/.venv/bin/python"
JOB="${1:-}"
mkdir -p logs
LOG="logs/news-${JOB}.log"
LOCK="logs/.${JOB}.lock"

# one at a time: the Brave free tier is rate limited and a second crawler just
# earns a ban
exec 9>"$LOCK"
flock -n 9 || { echo "$(date -Is) ${JOB} already running, skipping" >>"$LOG"; exit 0; }

{
  echo "=== $(date -Is) ${JOB} start"
  case "$JOB" in
    feed)      "$PY" research/news/news_fetch.py --pages 3 --pause 3.0 ;;
    news)      "$PY" research/news/news_daily.py ;;
    catalysts) "$PY" research/news/market_digest.py ;;
    *) echo "usage: news_cron.sh {feed|news|catalysts}"; exit 2 ;;
  esac
  echo "=== $(date -Is) ${JOB} done"
} >>"$LOG" 2>&1

# keep the logs from growing without bound
tail -n 2000 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"
