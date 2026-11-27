#!/bin/bash
# BSC Latency Probe v3.0
# Tests latency to BSC validator/dataseed endpoints only
# Goal: find best server location for your own custom BSC node
# Usage: bash latency-probe.sh

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'
BOLD='\033[1m'

ENDPOINTS=(
  "https://bsc-dataseed.binance.org"
  "https://bsc-dataseed1.binance.org"
  "https://bsc-dataseed2.binance.org"
  "https://bsc-dataseed3.binance.org"
  "https://bsc-dataseed4.binance.org"
  "https://bsc-dataseed.bnbchain.org"
  "https://bsc-dataseed1.defibit.io"
  "https://bsc-dataseed2.defibit.io"
  "https://bsc-dataseed3.defibit.io"
  "https://bsc-dataseed1.ninicoin.io"
  "https://bsc-dataseed2.ninicoin.io"
  "https://bsc-dataseed3.ninicoin.io"
  "https://puissant.48.club"
  "https://bsc-mainnet.blockrazor.xyz"
)

PAYLOAD='{"jsonrpc":"2.0","method":"eth_blockNumber","params":[],"id":1}'

print_header() {
  echo ""
  echo -e "${BOLD}============================================${NC}"
  echo -e "${BOLD} BSC Validator Latency Probe v3.0${NC}"
  echo -e "${BOLD}============================================${NC}"
  echo -e " Host    : $(hostname)"
  echo -e " IP      : $(curl -s --max-time 3 ifconfig.me 2>/dev/null || echo 'unknown')"
  echo -e " City    : $(curl -s --max-time 3 ipinfo.io/city 2>/dev/null || echo 'unknown')"
  echo -e " Country : $(curl -s --max-time 3 ipinfo.io/country 2>/dev/null || echo 'unknown')"
  echo -e " ISP     : $(curl -s --max-time 3 ipinfo.io/org 2>/dev/null || echo 'unknown')"
  echo -e " Date    : $(date)"
  echo -e "${BOLD}============================================${NC}"
  echo ""
}

run_probes() {
  echo -e "${BLUE}Testing ${#ENDPOINTS[@]} BSC validator endpoints...${NC}"
  echo ""

  BEST_MS=99999
  BEST_HOST=""
  SUM_MS=0
  COUNT=0

  for EP in "${ENDPOINTS[@]}"; do
    HOST=$(echo "$EP" | sed 's|https://||')

    RESULT=$(curl -s \
      --max-time 5 \
      -w "CONNECT:%{time_connect} TOTAL:%{time_total} HTTP:%{http_code}" \
      -o /tmp/bsc_resp.json \
      -X POST \
      -H "Content-Type: application/json" \
      -d "$PAYLOAD" \
      "$EP" 2>/dev/null)

    HTTP_CODE=$(echo "$RESULT" | grep -oP 'HTTP:\K[0-9]+')
    CONNECT_RAW=$(echo "$RESULT" | grep -oP 'CONNECT:\K[0-9.]+')
    TOTAL_RAW=$(echo "$RESULT" | grep -oP 'TOTAL:\K[0-9.]+')

    if [ -z "$CONNECT_RAW" ] || [ "$HTTP_CODE" != "200" ]; then
      printf "  %-45s ${RED}UNREACHABLE${NC}\n" "$HOST"
      continue
    fi

    CONNECT_MS=$(awk "BEGIN {printf \"%d\", $CONNECT_RAW * 1000}")
    TOTAL_MS_VAL=$(awk "BEGIN {printf \"%d\", $TOTAL_RAW * 1000}")

    BLOCK=$(cat /tmp/bsc_resp.json 2>/dev/null | grep -oP '"result":"\K[^"]+' | head -1)
    if [ -n "$BLOCK" ]; then
      BLOCK_DEC=$((16#${BLOCK#0x}))
      BLOCK_LABEL="block #$BLOCK_DEC"
    else
      BLOCK_LABEL="no block"
    fi

    if [ "$CONNECT_MS" -lt 20 ]; then
      COLOR=$GREEN
      RATING="EXCELLENT"
    elif [ "$CONNECT_MS" -lt 50 ]; then
      COLOR=$YELLOW
      RATING="GOOD"
    elif [ "$CONNECT_MS" -lt 100 ]; then
      COLOR=$YELLOW
      RATING="ACCEPTABLE"
    else
      COLOR=$RED
      RATING="TOO SLOW"
    fi

    printf "  %-45s connect: ${COLOR}%4dms${NC}  total: %4dms  [%-10s]  %s\n" \
      "$HOST" "$CONNECT_MS" "$TOTAL_MS_VAL" "$RATING" "$BLOCK_LABEL"

    SUM_MS=$((SUM_MS + CONNECT_MS))
    COUNT=$((COUNT + 1))

    if [ "$CONNECT_MS" -lt "$BEST_MS" ]; then
      BEST_MS=$CONNECT_MS
      BEST_HOST=$HOST
    fi
  done

  echo ""
  echo -e "${BOLD}============================================${NC}"

  if [ "$COUNT" -eq 0 ]; then
    echo -e " ${RED}All endpoints unreachable.${NC}"
    echo -e " Run this script directly on your candidate server."
    echo -e "${BOLD}============================================${NC}"
    return
  fi

  AVG=$((SUM_MS / COUNT))

  echo -e " Best endpoint : ${GREEN}$BEST_HOST${NC}"
  echo -e " Best latency  : ${GREEN}${BEST_MS}ms${NC}"
  echo -e " Average       : ${AVG}ms across $COUNT endpoints"
  echo ""

  if [ "$AVG" -lt 20 ]; then
    echo -e " Verdict: ${GREEN}${BOLD}EXCELLENT — co-located with validators. Perfect for sniping.${NC}"
  elif [ "$AVG" -lt 50 ]; then
    echo -e " Verdict: ${YELLOW}${BOLD}GOOD — same region as validators. Workable for sniping.${NC}"
  elif [ "$AVG" -lt 100 ]; then
    echo -e " Verdict: ${YELLOW}${BOLD}ACCEPTABLE — nearby. Marginal for sniping.${NC}"
  else
    echo -e " Verdict: ${RED}${BOLD}TOO SLOW — wrong location. Do not use for sniping.${NC}"
  fi

  echo ""
  echo -e " Best endpoint for your node peers:"
  echo -e " ${GREEN}https://$BEST_HOST${NC}"
  echo -e "${BOLD}============================================${NC}"
  echo ""
}

run_block_sync() {
  echo -e "${BLUE}Checking block sync health...${NC}"
  echo ""

  SYNC_ENDPOINTS=(
    "https://bsc-dataseed.binance.org"
    "https://bsc-dataseed.bnbchain.org"
    "https://bsc-dataseed1.defibit.io"
    "https://bsc-dataseed1.ninicoin.io"
  )

  MAX_BLOCK=0

  for EP in "${SYNC_ENDPOINTS[@]}"; do
    HOST=$(echo "$EP" | sed 's|https://||')
    RESPONSE=$(curl -s --max-time 5 \
      -X POST \
      -H "Content-Type: application/json" \
      -d "$PAYLOAD" \
      "$EP" 2>/dev/null)
    BLOCK=$(echo "$RESPONSE" | grep -oP '"result":"\K[^"]+' | head -1)
    if [ -n "$BLOCK" ]; then
      BLOCK_DEC=$((16#${BLOCK#0x}))
      printf "  %-45s block: #%d\n" "$HOST" "$BLOCK_DEC"
      if [ "$BLOCK_DEC" -gt "$MAX_BLOCK" ]; then
        MAX_BLOCK=$BLOCK_DEC
      fi
    else
      printf "  %-45s block: UNREACHABLE\n" "$HOST"
    fi
  done

  echo ""
  if [ "$MAX_BLOCK" -gt 0 ]; then
    echo -e " Latest known block : ${GREEN}#$MAX_BLOCK${NC}"
    echo -e " Healthy threshold  : within 2 blocks of latest"
  fi
  echo ""
}

print_header
run_probes
run_block_sync

echo -e "${BOLD}============================================${NC}"
echo -e " Done. Run on each candidate server to compare."
echo -e "${BOLD}============================================${NC}"
echo ""