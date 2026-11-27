"""Configuration objects. Plain dataclasses + JSON (no extra deps)."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
OUT_DIR = ROOT / "out"

# ── Binance endpoints ───────────────────────────────────────────────────────
# "um" = USDT-margined perpetual futures, "spot" = spot market.
ENDPOINTS = {
    "um": {
        "rest": "https://fapi.binance.com",
        "exchange_info": "/fapi/v1/exchangeInfo",
        "ticker_24h": "/fapi/v1/ticker/24hr",
        "klines": "/fapi/v1/klines",
        "ws": "wss://fstream.binance.com",   # host only; live.py appends /ws
        "vision": "https://data.binance.vision/data/futures/um",
        "taker_fee_bps": 5.0,   # 0.050% VIP0 taker
    },
    "spot": {
        "rest": "https://api.binance.com",
        "exchange_info": "/api/v3/exchangeInfo",
        "ticker_24h": "/api/v3/ticker/24hr",
        "klines": "/api/v3/klines",
        "ws": "wss://stream.binance.com:9443",
        "vision": "https://data.binance.vision/data/spot",
        "taker_fee_bps": 10.0,  # 0.100% VIP0 taker
    },
}


@dataclass
class UniverseConfig:
    """Which symbols we hunt on.

    The whole thesis is *low liquidity*: a whale can only move a book that is
    thin. Default band is the 24h equivalent of the live scanner's
    $10k-$2M/hour filter.
    """

    market: str = "um"                  # "um" | "spot"
    quote: str = "USDT"
    vol24h_min: float = 240_000.0       # ≈ $10k/h
    vol24h_max: float = 48_000_000.0    # ≈ $2M/h
    min_price: float = 1e-8
    max_symbols: int = 300
    exclude: tuple[str, ...] = ("BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT")


@dataclass
class DetectConfig:
    """Spike definition. All ratios are computed on CLOSED candles only.

    `vol_col="quote"` uses USD volume rather than base volume so the ratio is
    not distorted by the price move inside the spike candle itself.
    """

    vol_col: str = "quote"              # "quote" (USD) | "base"
    ma_window: int = 30                 # trailing baseline window, in bars
    prev_ratio_min: float = 8.0         # v / v[1]              (Pine leg 1)
    ma_ratio_min: float = 10.0          # v / SMA(v[1..N])      (Pine leg 2)
    z_min: float = 0.0                  # (v - mean) / std, 0 = disabled
    trades_ratio_min: float = 0.0       # trade-count spike, 0 = disabled
    min_spike_quote_vol: float = 50_000.0    # USD floor on the spike candle
    min_base_quote_vol: float = 500.0        # USD floor on the baseline mean
    max_pre_move: float = 1.0           # skip if |ret| over pre_move_bars already exceeded this
    pre_move_bars: int = 15
    cooldown_bars: int = 60             # per-symbol dedup after a detection
    require_close_gt_open: bool = False  # only bullish spike candles


@dataclass
class CostConfig:
    """Execution costs. In thin books slippage — not fees — kills the edge."""

    taker_fee_bps: float = 5.0
    notional_usd: float = 200.0
    # square-root market impact: slip_frac = slip_k * sqrt(notional / bar_quote_vol)
    slip_k: float = 0.05
    slip_floor_bps: float = 2.0
    slip_cap_bps: float = 300.0


@dataclass
class ExitConfig:
    """Trade management."""

    side: str = "long"                  # "long" | "short" | "rule"
    entry: str = "next_open"            # "next_open" (honest) | "spike_close" (optimistic bound)
    tp_pct: float = 0.06
    sl_pct: float = 0.03
    trail_pct: float = 0.0              # 0 = disabled
    trail_arm_pct: float = 0.0          # only arm the trail after this much profit
    max_hold_bars: int = 30


@dataclass
class Config:
    universe: UniverseConfig = None
    detect: DetectConfig = None
    cost: CostConfig = None
    exit: ExitConfig = None

    def __post_init__(self):
        self.universe = self.universe or UniverseConfig()
        self.detect = self.detect or DetectConfig()
        self.cost = self.cost or CostConfig()
        self.exit = self.exit or ExitConfig()

    # ── serialisation ──────────────────────────────────────────────────────
    def to_dict(self) -> dict:
        return {
            "universe": asdict(self.universe),
            "detect": asdict(self.detect),
            "cost": asdict(self.cost),
            "exit": asdict(self.exit),
        }

    def save(self, path: str | Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), indent=2))
        return path

    @classmethod
    def load(cls, path: str | Path) -> "Config":
        raw = json.loads(Path(path).read_text())
        return cls(
            universe=_build(UniverseConfig, raw.get("universe", {})),
            detect=_build(DetectConfig, raw.get("detect", {})),
            cost=_build(CostConfig, raw.get("cost", {})),
            exit=_build(ExitConfig, raw.get("exit", {})),
        )


def _build(cls, raw: dict):
    """Instantiate a dataclass from a dict, ignoring unknown keys."""
    known = {f.name for f in fields(cls)}
    kwargs = {k: v for k, v in raw.items() if k in known}
    # tuples survive a JSON round-trip as lists
    for f in fields(cls):
        if f.name in kwargs and f.type == "tuple[str, ...]":
            kwargs[f.name] = tuple(kwargs[f.name])
    return cls(**kwargs)


def override(cfg, **kwargs):
    """`replace()` that silently drops None values (argparse-friendly)."""
    clean = {k: v for k, v in kwargs.items() if v is not None}
    return replace(cfg, **clean) if clean else cfg


def endpoints(market: str) -> dict:
    if market not in ENDPOINTS:
        raise ValueError(f"unknown market {market!r}, expected one of {list(ENDPOINTS)}")
    return ENDPOINTS[market]
