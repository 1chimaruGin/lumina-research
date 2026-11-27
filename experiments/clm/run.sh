#!/usr/bin/env bash
# CLM-8B (Contrastive Language Model, Stanford/NVIDIA) on this box.
#
#   ./run.sh start | stop | status | logs
#
# Two services, as the official README lays out (github.com/Contrastive-LM/CLM):
#   :8090  vLLM serving the frozen Qwen3-8B encoder in POOLING mode (embeddings)
#   :8700  clm-serve -- the two 20M-param projection heads + the typed System-One
#          API and playground. Downloads the official head
#          (Contrastive-LM/CLM-v0.1-8B, 75 MB) to ~/.cache/clm on first start.
#
# Fit on a 16 GB RTX 5070 Ti: the bf16 Qwen3-8B is 16.4 GB and does not fit, so
# the encoder is Qwen's own FP8 checkpoint (9.4 GB). --enforce-eager skips CUDA
# graph capture (less VRAM, a little latency); --gpu-memory-utilization leaves
# room for whatever else holds ~1.4 GB on the card. Raise --max-model-len and
# clm-serve --max-tokens TOGETHER if states ever exceed 2048 tokens.
set -u
cd "$(dirname "$0")"
VENV=.venv; LOGS=logs; mkdir -p "$LOGS"
ENC=$(cat encoder_repo.txt 2>/dev/null || echo Qwen/Qwen3-8B-FP8)
VPID=$LOGS/vllm.pid; CPID=$LOGS/clm.pid

alive() { [ -f "$1" ] && kill -0 "$(cat "$1")" 2>/dev/null; }
wait_http() {  # url, seconds
  for _ in $(seq "$2"); do curl -sf --max-time 2 "$1" >/dev/null && return 0; sleep 1; done; return 1; }

case "${1:-status}" in
  start)
    if alive $VPID; then echo "vllm already running (pid $(cat $VPID))"; else
      # FP8 on Blackwell makes vLLM pick DeepGEMM, whose JIT asserts on a CUDA
      # toolkit directory (deep_jit backend.hpp:200 "home_path ... exists").
      # This box has the driver only, no nvcc. Off, vLLM uses its built-in FP8 kernels.
      export VLLM_USE_DEEP_GEMM=0
      nohup $VENV/bin/vllm serve "$ENC" --served-model-name qwen3-8b --runner pooling \
        --max-model-len 2048 --port 8090 --gpu-memory-utilization 0.80 \
        --max-num-seqs 32 --enforce-eager > $LOGS/vllm.log 2>&1 &
      echo $! > $VPID; echo "vllm starting pid $(cat $VPID) ($ENC) -> :8090"
    fi
    echo -n "waiting for the encoder (model load takes a few minutes) "
    for _ in $(seq 900); do
      curl -sf --max-time 2 http://127.0.0.1:8090/v1/models >/dev/null && break
      # fail fast: a dead engine must not cost a 15-minute wait
      alive $VPID || { echo; echo "vllm DIED during start -- root cause:"
        grep -E "Error|error:" $LOGS/vllm.log | grep -viE "error_handl|errors=" | head -3 | cut -c1-220; exit 1; }
      sleep 1
    done
    curl -sf --max-time 2 http://127.0.0.1:8090/v1/models >/dev/null && echo "up" || { echo "NOT up after 15 min -- see $LOGS/vllm.log"; exit 1; }
    if alive $CPID; then echo "clm-serve already running (pid $(cat $CPID))"; else
      nohup $VENV/bin/clm-serve --port 8700 --emb-url http://127.0.0.1:8090/v1/embeddings \
        --emb-model qwen3-8b --max-tokens 2048 > $LOGS/clm.log 2>&1 &
      echo $! > $CPID; echo "clm-serve starting pid $(cat $CPID) -> :8700"
    fi
    echo -n "waiting for clm-serve (downloads the head on first run) "
    for _ in $(seq 600); do
      curl -sf --max-time 2 http://127.0.0.1:8700/v1/models >/dev/null && break
      alive $CPID || { echo; echo "clm-serve DIED during start:"; tail -5 $LOGS/clm.log | cut -c1-220; exit 1; }
      sleep 1
    done
    curl -sf --max-time 2 http://127.0.0.1:8700/v1/models >/dev/null && echo "up" || { echo "NOT up -- see $LOGS/clm.log"; exit 1; }
    echo "playground: http://localhost:8700/" ;;
  stop)
    for p in $CPID $VPID; do alive $p && kill "$(cat $p)" && echo "stopped pid $(cat $p)"; rm -f $p; done ;;
  status)
    alive $VPID && echo "vllm      running (pid $(cat $VPID))  $(curl -sf --max-time 2 http://127.0.0.1:8090/v1/models >/dev/null && echo serving || echo 'not serving yet')" || echo "vllm      not running"
    alive $CPID && echo "clm-serve running (pid $(cat $CPID))  $(curl -sf --max-time 2 http://127.0.0.1:8700/v1/models >/dev/null && echo serving || echo 'not serving yet')" || echo "clm-serve not running"
    nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader 2>/dev/null | sed 's/^/gpu       /' ;;
  logs) tail -n 30 $LOGS/vllm.log; echo ---; tail -n 30 $LOGS/clm.log ;;
  *) echo "usage: $0 start|stop|status|logs"; exit 2 ;;
esac
