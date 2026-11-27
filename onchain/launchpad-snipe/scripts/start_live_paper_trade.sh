#!/bin/bash
# start_live_paper_trade.sh — start live paper trader.
#
# The active strategy is set by STRATEGY in live_paper_trade.py:
#   "EARLY_MOVER" — pre-KOL buyer-momentum entry at t=5s (validated $103-136/day at 0.06 BNB)
#   "KOL_GATE"    — legacy KOL-copy parasitic strategy (needs golden_pairs refresh)
#
# Brings up ClickHouse → (optionally) refreshes golden_pairs → launches the
# trader in the background. Safe to re-run; kills prior instance.
#
# Logs:    /tmp/paper_trade.log
# Trades:  $HOME/LuminaV2/live_paper_trades.csv  (+ lumina.trades, is_paper=1)
# Stop:    pkill -f live_paper_trade.py

set -u
REPO_ROOT="/home/kyi/LuminaV2"
VENV="$REPO_ROOT/platform/api/.venv"
ENV_FILE="$REPO_ROOT/onchain/launchpad-snipe/.env"
TRADER="$REPO_ROOT/onchain/launchpad-snipe/tools/live_paper_trade.py"
REFRESH="$REPO_ROOT/onchain/launchpad-snipe/tools/refresh_golden_pairs.py"
CH_START="$REPO_ROOT/onchain/launchpad-snipe/scripts/start_clickhouse.sh"
CSV_OUT="$REPO_ROOT/onchain/live_paper_trades.csv"
LOG="/tmp/paper_trade.log"

cd "$REPO_ROOT/onchain"

# Load .env (RPC URL etc.)
if [[ -f "$ENV_FILE" ]]; then
  set -a; source "$ENV_FILE"; set +a
else
  echo "WARN: $ENV_FILE not found; relying on shell env"
fi

# Activate venv (provides clickhouse-connect)
if [[ -f "$VENV/bin/activate" ]]; then
  source "$VENV/bin/activate"
else
  echo "ERROR: venv not found at $VENV"
  exit 1
fi

export PYTHONUNBUFFERED=1

# ── ClickHouse up? ──────────────────────────────────────────────────────────
bash "$CH_START" start > /tmp/ch_start.log 2>&1
if ! curl -sf http://127.0.0.1:8123/ping > /dev/null 2>&1; then
  echo "ERROR: ClickHouse not responding on :8123. See /tmp/ch_start.log"
  exit 1
fi

JST_NOW=$(TZ=Asia/Tokyo date +'%Y-%m-%d %H:%M:%S JST')
echo "═══════════════════════════════════════════════════════════════════"
echo "  start_live_paper_trade.sh — $JST_NOW"
echo "═══════════════════════════════════════════════════════════════════"

# ── Detect active strategy from live_paper_trade.py ─────────────────────────
STRATEGY=$(grep -m1 '^STRATEGY = ' "$TRADER" | sed -E 's/.*"(.*)".*/\1/')
echo "  Active strategy: $STRATEGY"

# Refresh golden_pairs only if KOL_GATE is the active strategy.
if [[ "$STRATEGY" == "KOL_GATE" ]]; then
  echo ""
  echo "[1/2] refresh_golden_pairs.py (6-week lookback)"
  python3 "$REFRESH" --lookback-weeks 6 > /tmp/refresh_golden_pairs.log 2>&1 \
    && echo "       ✓ $(grep -c '✓' /tmp/refresh_golden_pairs.log >/dev/null && tail -2 /tmp/refresh_golden_pairs.log | head -1)" \
    || echo "       WARN — refresh failed; continuing with existing golden_pairs (see /tmp/refresh_golden_pairs.log)"
else
  echo ""
  echo "[1/2] golden_pairs refresh: SKIPPED (not needed for $STRATEGY)"
fi

# ── Kill prior instance ─────────────────────────────────────────────────────
if pgrep -f "live_paper_trade.py" > /dev/null; then
  echo ""
  echo "Killing prior live_paper_trade.py instance..."
  pkill -f live_paper_trade.py
  sleep 2
fi

# ── Launch trader ───────────────────────────────────────────────────────────
echo ""
echo "[2/2] launching live_paper_trade.py — strategy=$STRATEGY"
nohup python3 -u "$TRADER" --output "$CSV_OUT" > "$LOG" 2>&1 &
PID=$!
sleep 2

if kill -0 "$PID" 2>/dev/null; then
  echo "  PID=$PID  ✓ running"
else
  echo "  ✗ failed to start — last 20 lines of $LOG:"
  tail -20 "$LOG"
  exit 1
fi

echo ""
echo "═══════════════════════════════════════════════════════════════════"
echo "  Trader log:    tail -f $LOG"
echo "  Trades CSV:    $CSV_OUT"
echo "  Trades in DB:  clickhouse-bin client --port=9000 -q 'SELECT count() FROM lumina.trades WHERE is_paper=1'"
echo "  Stop:          pkill -f live_paper_trade.py"
echo "═══════════════════════════════════════════════════════════════════"
