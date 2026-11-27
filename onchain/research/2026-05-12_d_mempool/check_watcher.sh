#!/usr/bin/env bash
# check_watcher.sh — periodic status report for d_mempool_watcher.py
#
# Appends a summary block to reports.log. Crontab line (every 5h):
#   0 */5 * * * /home/kyi/LuminaV2/onchain/research/2026-05-12_d_mempool/check_watcher.sh

set -u
DIR="/home/kyi/LuminaV2/onchain/research/2026-05-12_d_mempool"
LOG="$DIR/log.txt"
CSV="$DIR/confirmed_d_txs.csv"
REPORT="$DIR/reports.log"
SCRIPT_NAME="d_mempool_watcher.py"

now_utc=$(date -u "+%Y-%m-%d %H:%M:%S UTC")

{
  echo "========================================"
  echo "Report: $now_utc"
  echo "========================================"

  # 1. Process status
  pid=$(pgrep -f "$SCRIPT_NAME" | head -1)
  if [ -z "$pid" ]; then
    echo "STATUS: DEAD (no process found matching '$SCRIPT_NAME')"
  else
    etime=$(ps -p "$pid" -o etime= 2>/dev/null | xargs)
    rss=$(ps -p "$pid" -o rss= 2>/dev/null | xargs)
    pcpu=$(ps -p "$pid" -o pcpu= 2>/dev/null | xargs)
    echo "STATUS: ALIVE  pid=$pid  uptime=$etime  rss=${rss}KB  cpu=${pcpu}%"
  fi

  # 2. Latest heartbeat (most-recent line containing 'heartbeat')
  if [ -f "$LOG" ]; then
    hb=$(grep "heartbeat" "$LOG" 2>/dev/null | tail -1)
    [ -n "$hb" ] && echo "LATEST HEARTBEAT: $hb"
    # Sanity: proxy_events stream should be active. Flag if zero after >5min.
    proxy_evts=$(echo "$hb" | grep -oP 'proxy_events=[0-9,]+' | tr -d ',' | cut -d= -f2)
    if [ -n "$proxy_evts" ] && [ "$proxy_evts" = "0" ]; then
      # Get uptime hours from heartbeat
      uph=$(echo "$hb" | grep -oP 'uptime=[0-9.]+h' | tr -d 'uptime=h')
      if [ -n "$uph" ]; then
        warn=$(awk "BEGIN{print ($uph > 0.1)}")
        [ "$warn" = "1" ] && echo "WARN: proxy_events=0 after ${uph}h — d-confirmed subscription may be silently broken!"
      fi
    fi
  else
    echo "LOG: not found at $LOG"
  fi

  # 3. CSV summary — count + % seen in mempool + median lead time
  if [ -f "$CSV" ]; then
    n_total=$(($(wc -l < "$CSV") - 1))   # subtract header
    if [ "$n_total" -gt 0 ]; then
      n_seen=$(awk -F, 'NR>1 && $5==1' "$CSV" | wc -l)
      n_miss=$(awk -F, 'NR>1 && $5==0' "$CSV" | wc -l)
      pct_seen=$(awk -v s="$n_seen" -v t="$n_total" 'BEGIN{ if(t>0) printf "%.1f", 100*s/t; else print "0.0" }')
      # median lead time (column 6) over rows where it's set
      median=$(awk -F, 'NR>1 && $6!="" {print $6}' "$CSV" | sort -n | \
               awk 'BEGIN{c=0} {a[c++]=$1} END{ if(c==0){print "n/a"} else if(c%2){print a[int(c/2)]"ms"} else {printf "%.0fms\n", (a[c/2-1]+a[c/2])/2} }')
      echo "CSV: $n_total D-confirmed events  ($n_seen in_pending / $n_miss missed)  seen=${pct_seen}%  median_lead=$median"
      # Verdict
      if [ "$n_total" -ge 5 ]; then
        if [ "$n_seen" -gt 0 ]; then
          echo "VERDICT: D txs ARE visible in public mempool ($n_seen of $n_total). Same-block copy is feasible."
        else
          echo "VERDICT (preliminary): 0/$n_total D txs in pending — leaning toward private RPC. Need more samples."
        fi
      else
        echo "VERDICT: insufficient samples ($n_total < 5). Keep collecting."
      fi
    else
      echo "CSV: header only — no D events confirmed yet."
    fi
  else
    echo "CSV: not created yet"
  fi

  # 4. Recent errors (last 50 log lines, filter to alarms)
  if [ -f "$LOG" ]; then
    errs=$(tail -200 "$LOG" 2>/dev/null | grep -Ei "error|reject|disconnected|429|403|fail|traceback" | tail -5)
    if [ -n "$errs" ]; then
      echo "RECENT ERRORS (last 5):"
      printf '  %s\n' "$errs"
    else
      echo "RECENT ERRORS: none in last 200 log lines"
    fi
  fi

  echo
} >> "$REPORT" 2>&1
