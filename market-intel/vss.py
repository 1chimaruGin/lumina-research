#!/usr/bin/env python3
"""
Plain-script entry point, so you never need `python -m vss`.

    python vss.py universe
    python vss.py download --days 60
    python vss.py detect --symbols BLESSUSDT
    python vss.py research --horizon 15
    python vss.py backtest --all-sides --slip-sweep
    python vss.py live --market um

Identical to `python -m vss` — same arguments, same behaviour.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from vss.cli import main

if __name__ == "__main__":
    sys.exit(main())
