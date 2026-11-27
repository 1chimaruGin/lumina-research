#!/bin/bash

# You may need to install websocat: sudo apt install websocat
# Endpoints for May 2026 MEV Landscape
declare -A MEMPOOL_ENDPOINTS=(
  ["Local-Node-TxPool"]="http://127.0.0.1:8545"
  ["NodeReal-Mempool"]="https://bsc-mainnet.nodereal.io/v1/your-api-key"
  ["bloXroute-BDN-Feed"]="https://germany.bsc.bloxroute.com"
  ["Pancake-Private-RPC"]="https://nodes.pancakeswap.com"
)

echo "--- BNB Chain Mempool Latency Checker ---"
echo "Testing TxPool response and WebSocket Handshake..."
echo "--------------------------------------------------"

for NAME in "${!MEMPOOL_ENDPOINTS[@]}"; do
    TARGET=${MEMPOOL_ENDPOINTS[$NAME]}

    # 1. Measure TxPool Status Response (Internal Node Latency)
    # This measures how fast the node can return the current count of pending txs.
    TXPOOL_LATENCY=$(curl -o /dev/null -s -w '%{time_total}\n' \
        -X POST -H "Content-Type: application/json" \
        --data '{"jsonrpc":"2.0","method":"txpool_status","params":[],"id":1}' \
        "$TARGET")
    
    # 2. Measure TCP Handshake + SSL (Time to First Byte)
    TTFB=$(curl -o /dev/null -s -w '%{time_starttransfer}\n' "$TARGET")

    MS_TX=$(echo "$TXPOOL_LATENCY * 1000" | bc -l)
    MS_TTFB=$(echo "$TTFB * 1000" | bc -l)

    printf "%-20s | TxPool: %8.2f ms | Handshake: %8.2f ms\n" "$NAME" "$MS_TX" "$MS_TTFB"
done

echo "--------------------------------------------------"
echo "TARGET: For Four.meme/Flap sniping, TxPool response must be < 50ms."