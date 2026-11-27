#!/usr/bin/env bash
# Start / stop the live paper-trading app.   ./live/run.sh start|stop|status|log
cd "$(dirname "$0")/.."
PIDF=live/app.pid
case "$1" in
  start) if [ -f $PIDF ] && kill -0 "$(cat $PIDF)" 2>/dev/null; then echo "already running (pid $(cat $PIDF))"; exit 0; fi
         nohup ./.venv/bin/python -m live.main > live/logs/stdout.log 2>&1 & echo $! > $PIDF
         echo "started pid $(cat $PIDF) -> http://localhost:8080" ;;
  stop)  [ -f $PIDF ] && kill "$(cat $PIDF)" 2>/dev/null && rm -f $PIDF && echo stopped || echo "not running" ;;
  status) [ -f $PIDF ] && kill -0 "$(cat $PIDF)" 2>/dev/null && echo "running (pid $(cat $PIDF))" || echo "not running";
         curl -s -m 5 localhost:8080/api/status; echo ;;
  log)   tail -n 40 live/logs/stdout.log ;;
  *) echo "usage: $0 start|stop|status|log" ;;
esac
