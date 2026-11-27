#!/usr/bin/env bash
# Keep the four live processes up and say so when one had to be restarted.
#
#   live/supervise.sh            check, restart what is down, log + Telegram on any action
#   live/supervise.sh --check    report only, change nothing
#
# From cron (see RESEARCH.md §6 item 6):
#   */5 * * * *  /home/kyi/LuminaV2/market-intel/live/supervise.sh
#   @reboot      sleep 90; /home/kyi/LuminaV2/market-intel/live/supervise.sh
#
# Liveness is read from pid files and the health URL only -- never from process
# names (a pattern match once found the shell running the check itself).
set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"
PY="$REPO/.venv/bin/python"
LOG="$REPO/live/logs/supervise.log"
STAMPS="$REPO/live/logs/.supervise"
CF="${CLOUDFLARED:-$HOME/.local/bin/cloudflared}"
DRY=0; [ "${1:-}" = "--check" ] && DRY=1
mkdir -p live/logs "$STAMPS"
# one supervisor at a time: a repair after a sleep can take longer than the 5-minute cron step
# children are started with 9>&- so they never inherit (and hold) this lock -- on 2026-10-23 they
# did, and every later run exited here silently for three days
exec 9>"$STAMPS/run.lock"; flock -n 9 || exit 0

# planned maintenance: `touch live/logs/.supervise/maintenance` pauses all actions (remove it afterwards;
# a stamp older than 2 h is ignored so a forgotten one cannot silence the supervisor)
if [ -f "$STAMPS/maintenance" ] && [ $(( $(date +%s) - $(stat -c %Y "$STAMPS/maintenance") )) -lt 7200 ]; then
  [ $DRY = 1 ] && echo "maintenance stamp present — supervisor paused"; exit 0
fi

note()  { if [ $DRY = 1 ]; then echo "$*"; else echo "$(date -u +%FT%TZ) $*" >> "$LOG"; fi; }   # --check never writes the log
alert() { note "ALERT $*"; [ $DRY = 1 ] || "$PY" -m live.notify "$*" >/dev/null 2>&1 || true; }
# alive <pidfile> <expected text in that pid's own command line>: after a reboot a stale pid file can name an
# unrelated process (or one we cannot see), so a bare `kill -0` is not proof -- read /proc/<pid>/cmdline
alive() {
  local p; p=$(cat "$1" 2>/dev/null) || return 1
  [ -n "$p" ] && [ -r "/proc/$p/cmdline" ] || return 1
  tr '\0' ' ' < "/proc/$p/cmdline" | grep -qF -- "$2"
}
# once per hour per key, so a condition that persists does not page every 5 minutes
ratelimited() { local f="$STAMPS/$1"; if [ -f "$f" ] && [ $(( $(date +%s) - $(stat -c %Y "$f") )) -lt 3600 ]; then return 0; fi; touch "$f"; return 1; }

restart_app() {   # clean stop (flush ~4 min), wait for the old process to exit, start
  local old; old=$(cat live/app.pid 2>/dev/null)
  ./live/run.sh stop >> "$LOG" 2>&1
  for _ in $(seq 1 120); do [ -n "$old" ] && [ -d "/proc/$old" ] || break; sleep 5; done
  ./live/run.sh start >> "$LOG" 2>&1 9>&-
}

# ---- 0. the PC slept or was off: the live streams never resend missed minutes --------------
# cron runs every 5 min, so a gap > 15 min since the last run means the machine was not running.
# Fill the missing window in the store for every symbol, then restart the app: its start-up
# backfill re-detects and scores the spikes it missed (seen on 2026-10-21: 6.5 h asleep, 0 spikes).
NOW=$(date +%s); PREV=$(cat "$STAMPS/last_run" 2>/dev/null || echo "$NOW")
if [ $DRY = 0 ]; then echo "$NOW" > "$STAMPS/last_run"; fi
GAP=$(( NOW - PREV ))
if [ "$GAP" -gt 900 ]; then
  FROM=$(date -u -d "@$((PREV - 600))" +"%F %H:%M"); TO=$(date -u -d "@$((NOW - 120))" +"%F %H:%M")
  note "clock gap ${GAP}s since the last run: filling $FROM -> $TO UTC and restarting the app"
  if [ $DRY = 0 ]; then
    "$PY" research/ops/fill_store_gap.py --from "$FROM" --to "$TO" --concurrency 6 >> "$LOG" 2>&1
    restart_app
    alert "PC was asleep/off ~$((GAP/60)) min — filled the missing bars ($FROM → $TO UTC) and restarted the app so missed spikes are re-detected"
    sleep 20
  fi
fi

# ---- 1. the app: health URL first, pid file second ------------------------
STATUS="$(curl -sf -m 8 http://localhost:8080/api/status 2>/dev/null || true)"
if [ -z "$STATUS" ]; then
  if alive live/app.pid "live.main"; then
    note "app pid $(cat live/app.pid) alive but /api/status not answering"
    ratelimited app_unresponsive || alert "live app not answering on :8080 (pid alive) — not restarted automatically"
  else
    note "app down"
    if [ $DRY = 0 ]; then ./live/run.sh start >> "$LOG" 2>&1 9>&-; fi
    alert "live app was down — restarted"
  fi
else
  # staleness: newest Binance minute vs the clock (the stream reconnects itself; past 30 min it has not)
  AGE=$("$PY" -c 'import json,sys,time; s=json.loads(sys.stdin.read()); t=s.get("last_minute_binance") or 0; print(int(time.time()-t/1000) if t else -1)' <<<"$STATUS" 2>/dev/null || echo -1)
  if [ "$AGE" -gt 1800 ]; then
    note "binance feed stale ${AGE}s"
    if [ $DRY = 0 ]; then restart_app; fi
    alert "binance feed stale for $((AGE/60)) min — app restarted (tails flushed on stop)"
  elif [ "$AGE" -gt 600 ]; then
    note "binance feed ${AGE}s behind"
    ratelimited feed_lag || alert "binance feed $((AGE/60)) min behind (not restarted yet)"
  else
    [ $DRY = 1 ] && echo "app ok (binance feed ${AGE}s behind)"
  fi
fi

# ---- 2. the tunnel ---------------------------------------------------------
if alive live/logs/cloudflared.pid "cloudflared tunnel"; then
  [ $DRY = 1 ] && echo "tunnel ok (pid $(cat live/logs/cloudflared.pid)) $(cat live/logs/tunnel_url.txt 2>/dev/null)"
else
  note "tunnel down"
  if [ $DRY = 0 ] && [ -x "$CF" ]; then
    nohup "$CF" tunnel --no-autoupdate --url http://localhost:8080 > live/logs/cloudflared.log 2>&1 9>&- &
    echo $! > live/logs/cloudflared.pid
    URL=""; for _ in 1 2 3 4 5 6 7 8 9 10; do sleep 3; URL=$(grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' live/logs/cloudflared.log | tail -1); [ -n "$URL" ] && break; done
    echo "$URL" > live/logs/tunnel_url.txt
    alert "tunnel restarted: ${URL:-url not found yet, see live/logs/cloudflared.log}"
  elif [ $DRY = 0 ]; then
    ratelimited no_cloudflared || alert "tunnel down and cloudflared not found at $CF"
  fi
fi

# ---- 3. the shadow agent ---------------------------------------------------
if alive live/logs/agent_shadow.pid "live.agent_shadow"; then
  [ $DRY = 1 ] && echo "shadow agent ok (pid $(cat live/logs/agent_shadow.pid))"
else
  note "shadow agent down"
  if [ $DRY = 0 ]; then
    nohup "$PY" -m live.agent_shadow --theta 0.25 --cut-from 30 >> live/logs/agent_shadow.log 2>&1 9>&- &
    echo $! > live/logs/agent_shadow.pid
  fi
  alert "shadow agent was down — restarted (theta 0.25, cut from 30)"
fi

# ---- 4. once a day after 01:00 UTC: are there holes in the store? -----------
TODAY=$(date -u +%F); HOUR=$(date -u +%H)
if [ "$HOUR" -ge 1 ] && [ ! -f "$STAMPS/scan_$TODAY" ]; then
  if [ $DRY = 0 ]; then
    touch "$STAMPS/scan_$TODAY"
    # symbols in the store that the app does not stream (excluded majors/stables, delisted) only get bars
    # from REST: fill the two days before the daily cut for every stored symbol, then scan
    FROM=$(date -u -d "$TODAY -2 day" +"%F 00:00"); TO=$(date -u -d "$TODAY -1 day" +"%F 23:59")
    "$PY" research/ops/fill_store_gap.py --from "$FROM" --to "$TO" --concurrency 6 >> "$LOG" 2>&1
    OUT=$("$PY" research/ops/fill_store_gap.py --scan 2>&1 | tail -n 12)
    echo "$OUT" >> "$LOG"
    if ! grep -q "^0 holes" <<<"$OUT"; then alert "store scan after the daily REST fill: $(tail -n 1 <<<"$OUT") — run research/ops/fill_store_gap.py"; fi
  else
    echo "would run the daily store scan"
  fi
fi
[ $DRY = 1 ] && echo "check done"
exit 0
