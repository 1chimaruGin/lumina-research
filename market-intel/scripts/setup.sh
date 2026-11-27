#!/usr/bin/env bash
# One-time setup: virtualenv + deps.
set -euo pipefail
cd "$(dirname "$0")/.."

python3 -m venv .venv
./.venv/bin/pip install --upgrade pip
./.venv/bin/pip install -r requirements.txt

echo
echo "done. next:"
echo "  ./.venv/bin/python -m vss universe"
echo "  ./.venv/bin/python -m vss download --days 60"
