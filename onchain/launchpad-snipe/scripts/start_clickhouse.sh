#!/bin/bash
# ─────────────────────────────────────────────────────────────────────────────
# start_clickhouse.sh — Start ClickHouse server for launchpad_snipe.
#
# - Data dir:    launchpad-snipe/data/clickhouse/
# - Log dir:     launchpad-snipe/data/clickhouse_logs/
# - Config:      generated under data/clickhouse/config.xml on first run
# - HTTP port:   8123 (used by Python + C++ via libcurl)
# - Native port: 9000 (clickhouse-client default)
# - Binary:      bsc-analyzer/clickhouse-bin (already vendored)
#
# Idempotent: if a server is already running on this data dir, it does nothing.
#
# Usage:
#   bash launchpad-snipe/scripts/start_clickhouse.sh        # start in background
#   bash launchpad-snipe/scripts/start_clickhouse.sh stop   # stop running server
#   bash launchpad-snipe/scripts/start_clickhouse.sh status # report state
# ─────────────────────────────────────────────────────────────────────────────
set -e

CH_BIN=/home/kyi/LuminaV2/onchain/bsc-analyzer/clickhouse-bin
CH_ROOT=/home/kyi/LuminaV2/onchain/launchpad-snipe/data/clickhouse
CH_LOGS=/home/kyi/LuminaV2/onchain/launchpad-snipe/data/clickhouse_logs
CH_USER=/home/kyi/LuminaV2/onchain/launchpad-snipe/data/clickhouse_user
SCHEMA=/home/kyi/LuminaV2/onchain/launchpad-snipe/db/schema.sql
PIDFILE=$CH_ROOT/clickhouse.pid
HTTP_PORT=8123
NATIVE_PORT=9000

cmd=${1:-start}

is_running() {
  if [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then
    return 0
  fi
  return 1
}

case "$cmd" in
  start)
    if is_running; then
      echo "ClickHouse already running (pid $(cat "$PIDFILE"))"
      exit 0
    fi

    mkdir -p "$CH_ROOT" "$CH_LOGS" "$CH_USER"

    # Generate minimal config if absent. Bind only to localhost.
    cfg="$CH_ROOT/config.xml"
    if [ ! -f "$cfg" ]; then
      cat > "$cfg" <<EOF
<clickhouse>
  <logger>
    <level>warning</level>
    <log>$CH_LOGS/clickhouse-server.log</log>
    <errorlog>$CH_LOGS/clickhouse-server.err.log</errorlog>
    <size>500M</size>
    <count>3</count>
  </logger>
  <http_port>$HTTP_PORT</http_port>
  <tcp_port>$NATIVE_PORT</tcp_port>
  <listen_host>127.0.0.1</listen_host>
  <path>$CH_ROOT/store/</path>
  <tmp_path>$CH_ROOT/tmp/</tmp_path>
  <user_files_path>$CH_ROOT/user_files/</user_files_path>
  <format_schema_path>$CH_ROOT/format_schemas/</format_schema_path>
  <users_config>users.xml</users_config>
  <default_profile>default</default_profile>
  <default_database>lumina</default_database>
  <max_server_memory_usage_to_ram_ratio>0.5</max_server_memory_usage_to_ram_ratio>
  <mark_cache_size>536870912</mark_cache_size>
  <uncompressed_cache_size>1073741824</uncompressed_cache_size>
</clickhouse>
EOF
    fi

    users="$CH_ROOT/users.xml"
    if [ ! -f "$users" ]; then
      cat > "$users" <<'EOF'
<clickhouse>
  <profiles>
    <default>
      <max_memory_usage>4000000000</max_memory_usage>
      <use_uncompressed_cache>0</use_uncompressed_cache>
      <load_balancing>random</load_balancing>
    </default>
  </profiles>
  <users>
    <default>
      <password></password>
      <networks><ip>::1</ip><ip>127.0.0.1</ip></networks>
      <profile>default</profile>
      <quota>default</quota>
    </default>
  </users>
  <quotas>
    <default><interval><duration>3600</duration></interval></default>
  </quotas>
</clickhouse>
EOF
    fi

    echo "Starting ClickHouse..."
    nohup "$CH_BIN" server \
      --config-file="$cfg" \
      > "$CH_LOGS/start.log" 2>&1 &
    echo $! > "$PIDFILE"

    # Wait for HTTP port to come up
    for _ in $(seq 1 30); do
      if curl -sf "http://127.0.0.1:$HTTP_PORT/ping" > /dev/null 2>&1; then
        echo "ClickHouse ready (pid $(cat "$PIDFILE"), http=$HTTP_PORT, native=$NATIVE_PORT)"
        break
      fi
      sleep 1
    done

    if ! curl -sf "http://127.0.0.1:$HTTP_PORT/ping" > /dev/null 2>&1; then
      echo "ERROR: ClickHouse failed to start. See $CH_LOGS/start.log and $CH_LOGS/clickhouse-server.err.log"
      exit 1
    fi

    # Apply schema (idempotent, uses CREATE … IF NOT EXISTS)
    echo "Applying schema..."
    if "$CH_BIN" client --port=$NATIVE_PORT --multiquery < "$SCHEMA"; then
      echo "Schema applied."
    else
      echo "WARN: schema apply returned non-zero. Inspect with: $CH_BIN client --port=$NATIVE_PORT"
    fi
    ;;

  stop)
    if is_running; then
      pid=$(cat "$PIDFILE")
      echo "Stopping ClickHouse (pid $pid)..."
      kill "$pid"
      for _ in $(seq 1 10); do
        if ! kill -0 "$pid" 2>/dev/null; then break; fi
        sleep 1
      done
      rm -f "$PIDFILE"
      echo "Stopped."
    else
      echo "Not running."
    fi
    ;;

  status)
    if is_running; then
      echo "ClickHouse running (pid $(cat "$PIDFILE"))"
      curl -sf "http://127.0.0.1:$HTTP_PORT/ping" && echo " (http $HTTP_PORT OK)"
    else
      echo "Not running."
    fi
    ;;

  *)
    echo "Usage: $0 {start|stop|status}"
    exit 1
    ;;
esac
