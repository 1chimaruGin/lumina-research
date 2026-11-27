"""
vss — Volume Spike Scanner.

Research + live detection of manipulated volume spikes on low-liquidity
CEX perpetuals/spot pairs.

Pipeline:
    universe  -> pick low-liquidity symbols
    download  -> bulk 1m klines from data.binance.vision (free, no rate limit)
    detect    -> vectorised spike events on CLOSED candles (no repaint)
    research  -> conditional vs unconditional forward-return edge table
    backtest  -> bar-by-bar sim with fees + sqrt-impact slippage
    sweep     -> walk-forward param selection (train/OOS folds)
    live      -> websocket scanner, sub-second detection
"""

__version__ = "0.1.0"
