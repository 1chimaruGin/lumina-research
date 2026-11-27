#!/usr/bin/env bash
# ============================================================
# KOL Dataset Pipeline — runs all 5 steps in order
# Usage:
#   ./run_pipeline.sh            # full run (resumes from last checkpoint)
#   ./run_pipeline.sh --force    # re-run all steps from scratch
#   ./run_pipeline.sh --from 3  # start from step 3
# ============================================================

set -euo pipefail

VENV="/home/kyi/LuminaV2/platform/api/.venv/bin/activate"
SCRIPTS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/scripts"

FROM_STEP=1
FORCE=""

# Parse args
while [[ $# -gt 0 ]]; do
    case "$1" in
        --force) FORCE="--force"; shift ;;
        --from)  FROM_STEP="$2"; shift 2 ;;
        *) echo "Unknown arg: $1"; exit 1 ;;
    esac
done

echo "================================================================"
echo " KOL Dataset Pipeline"
echo " From step: ${FROM_STEP}  |  Force: ${FORCE:-no}"
echo "================================================================"

# Activate venv
source "$VENV"
echo "Python: $(python3 --version)"
echo ""

run_step() {
    local step="$1"
    local script="$2"
    local desc="$3"
    shift 3
    local extra_args=("$@")

    if [[ "$step" -lt "$FROM_STEP" ]]; then
        echo "[SKIP step ${step}] ${desc}"
        return
    fi

    echo ""
    echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
    echo " STEP ${step}: ${desc}"
    echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
    local start=$(date +%s)

    python3 "${SCRIPTS_DIR}/${script}" ${FORCE} "${extra_args[@]}"

    local elapsed=$(( $(date +%s) - start ))
    echo ""
    echo "✓ Step ${step} done in ${elapsed}s"
}

run_step 1 "01_fetch_trades.py"  "Fetch KOL wallet trades (BscScan API v2 / optional Moralis)"
run_step 2 "02_build_signals.py" "Build multi-KOL signals"
run_step 3 "03_enrich_rpc.py"    "RPC enrichment (entry mcap + micro-structure)"
run_step 4 "04_compute_peaks.py" "Compute peak/low labels"
run_step 5 "05_finalize.py"      "Finalize + deployer enrichment + validate"

echo ""
echo "================================================================"
echo " PIPELINE COMPLETE"
echo " Output: data/final/kol_dataset_300d.jsonl"
echo "================================================================"
echo ""

# Quick stats
if [[ -f "data/final/kol_dataset_300d.jsonl" ]]; then
    ROWS=$(wc -l < "data/final/kol_dataset_300d.jsonl")
    echo "Rows: ${ROWS}"
    echo ""
    echo "Running insight calculator..."
    python3 ../bsc-analyzer/scripts/insight_calculator.py \
        --input data/final/kol_dataset_300d.jsonl \
        --no-color \
        | head -20
fi
