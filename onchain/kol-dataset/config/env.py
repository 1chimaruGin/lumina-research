"""
Load environment variables from .env files (no shell export needed).

Order (first wins for each key — existing os.environ is never overwritten):
  1. kol-dataset/.env
  2. ../kol-tracker/.env (optional fallback for shared keys)

Call load_env() once at startup.

Common keys used by kol-dataset scripts:
  QUICK_NODE_BSC_RPC / QUICKNODE_RPC_URL — JSON-RPC
  MORALIS_API_KEY — optional (legacy; 01_fetch_trades uses BscScan, not Moralis)
  BSCSCAN_API_KEY / ETHERSCAN_API_KEY — 01_fetch_trades (BscScan → api.etherscan.io/v2, chainid 56)
  FETCH_TRADES_PROVIDER — optional default for 01_fetch_trades: bscscan | moralis
  MORALIS_API_KEY — optional; 01_fetch_trades --provider moralis
"""
from __future__ import annotations

import os
from pathlib import Path

# kol-dataset/ (parent of config/)
DATASET_ROOT = Path(__file__).resolve().parent.parent

# Repo root (LuminaV2): sibling kol-tracker/.env
_REPO_ROOT = DATASET_ROOT.parent
_KOL_TRACKER_ENV = _REPO_ROOT / "kol-tracker" / ".env"

_ENV_FILES = (
    DATASET_ROOT / ".env",
    _REPO_ROOT / ".env",
    _KOL_TRACKER_ENV,
)


def _load_one_env_file(path: Path) -> None:
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = val


def load_env() -> None:
    """Load from kol-dataset/.env and optionally kol-tracker/.env. Silent if files are missing."""
    for path in _ENV_FILES:
        if path.is_file():
            _load_one_env_file(path)


def get(key: str, default: str = "") -> str:
    return os.environ.get(key, default)
