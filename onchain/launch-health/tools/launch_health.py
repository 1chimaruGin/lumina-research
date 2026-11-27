"""
launch_health.py — core per-token launch-health scoring (mode-agnostic).

Used by both backtest mode (historical scoring on lumina.token_buyers) and
live mode (event-driven WSS scoring). The same scoring code, different
data sources.

Spec: launch-health/docs/DESIGN.md
"""
import math
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class TokenState:
    """Accumulated state for a single token, updated event-by-event."""
    token_addr: str
    dev_wallet: str
    create_block: int
    # Holders (unique non-dev buyers)
    non_dev_buyers_b3: set = field(default_factory=set)
    non_dev_buyers_b10: set = field(default_factory=set)
    non_dev_buyers_b30: set = field(default_factory=set)
    # Distribution: per-buyer net token balance (buys - sells, in raw token wei)
    balances: dict = field(default_factory=dict)
    # Bundle: buyers per block (for first few blocks)
    block_buyers: dict = field(default_factory=dict)  # block_offset → set of buyers
    # Dev sells
    dev_sold: bool = False
    dev_sold_block_offset: Optional[int] = None
    # Total supply (assumed 1B for fourmeme, can override)
    total_supply: float = 1_000_000_000.0
    # Last event block-offset
    last_event_offset: int = 0


def update_state(state: TokenState, *,
                 block: int, log_index: int, is_buy: bool,
                 actor: str, quote_in: int, tokens_out: int):
    """Update state with one event. Quote/tokens_out in raw wei (1e18)."""
    actor = actor.lower()
    offset = block - state.create_block
    state.last_event_offset = max(state.last_event_offset, offset)
    is_dev = (actor == state.dev_wallet.lower())

    # Track dev sells
    if is_dev and not is_buy:
        state.dev_sold = True
        if state.dev_sold_block_offset is None:
            state.dev_sold_block_offset = offset

    # Track non-dev unique buyers in windows
    if is_buy and not is_dev:
        if offset <= 3:  state.non_dev_buyers_b3.add(actor)
        if offset <= 10: state.non_dev_buyers_b10.add(actor)
        if offset <= 30: state.non_dev_buyers_b30.add(actor)

    # Track buyers per block (for bundle detection)
    if is_buy and not is_dev and offset <= 5:
        state.block_buyers.setdefault(offset, set()).add(actor)

    # Track balances (token amount, not BNB)
    # On bonding curve buys: actor receives tokens_out
    # On bonding curve sells: actor sells `quote_in` worth (we already track via decrement)
    # Schema: for both buy and sell, `quote_in` is BNB, `tokens_out` is tokens.
    # Buy:   buyer pays BNB (quote_in), receives tokens (tokens_out → +balance)
    # Sell:  seller pays tokens (tokens_out, but with negative net effect), receives BNB
    #        For sells we treat tokens_out as the size the seller gave up → -balance
    if is_buy:
        state.balances[actor] = state.balances.get(actor, 0) + tokens_out
    else:
        # On a sell, the "tokens_out" field actually describes tokens the seller burned.
        state.balances[actor] = state.balances.get(actor, 0) - tokens_out


def _sigmoid(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-x)) if -50 < x < 50 else (0.0 if x < 0 else 1.0)


@dataclass
class HealthScore:
    holders_score:      float
    distribution_score: float
    bundle_score:       float
    velocity_score:     float
    dev_sell_score:     float
    combined:           float
    # Diagnostics
    n_holders_b3:       int
    n_holders_b10:      int
    n_holders_b30:      int
    top1_pct:           float
    bundle_buyers_b1:   int
    velocity_b3_to_b10: int
    dev_sold:           bool
    dev_sold_block:     Optional[int]


# Component weights from launch-health/docs/DESIGN.md
W_HOLDERS = 0.25
W_DISTRIBUTION = 0.25
W_BUNDLE = 0.20
W_VELOCITY = 0.15
W_DEV_SELL = 0.15


def score(state: TokenState) -> HealthScore:
    """Compute current launch-health score from state."""
    n_b3  = len(state.non_dev_buyers_b3)
    n_b10 = len(state.non_dev_buyers_b10)
    n_b30 = len(state.non_dev_buyers_b30)

    # 1. holders score: sigmoid centered at 5 buyers in 10 blocks
    holders_score = _sigmoid((n_b10 - 5) / 3.0)

    # 2. distribution: top-1 holder concentration
    top1 = max(state.balances.values(), default=0)
    top1_pct = (top1 / state.total_supply / 1e18) if state.total_supply > 0 else 0
    if top1_pct <= 0.05:
        distribution_score = 1.0
    elif top1_pct >= 0.15:
        distribution_score = 0.0
    else:
        distribution_score = max(0.0, 1.0 - (top1_pct - 0.05) / 0.10)

    # 3. bundle: distinct non-dev buyers in block-1 (right after dev seed)
    bundle_buyers_b1 = len(state.block_buyers.get(1, set()))
    if bundle_buyers_b1 == 0:
        bundle_score = 1.0
    elif bundle_buyers_b1 >= 5:
        bundle_score = 0.0
    else:
        bundle_score = max(0.0, 1.0 - bundle_buyers_b1 / 5.0)

    # 4. velocity: new buyers in blocks 4-10 vs first 3
    velocity_count = max(0, n_b10 - n_b3)
    velocity_score = min(1.0, velocity_count / 8.0)

    # 5. dev sell: hard veto if dev sold in first 134 blocks
    dev_sell_score = 0.0 if state.dev_sold else 1.0

    combined = (
        W_HOLDERS      * holders_score
      + W_DISTRIBUTION * distribution_score
      + W_BUNDLE       * bundle_score
      + W_VELOCITY     * velocity_score
      + W_DEV_SELL     * dev_sell_score
    )
    # Hard veto: if dev sold OR bundled, combined gets capped at 0
    if state.dev_sold and (state.dev_sold_block_offset or 0) <= 134:
        combined = 0.0
    if bundle_buyers_b1 >= 5:
        combined = 0.0

    return HealthScore(
        holders_score=round(holders_score, 4),
        distribution_score=round(distribution_score, 4),
        bundle_score=round(bundle_score, 4),
        velocity_score=round(velocity_score, 4),
        dev_sell_score=round(dev_sell_score, 4),
        combined=round(combined, 4),
        n_holders_b3=n_b3,
        n_holders_b10=n_b10,
        n_holders_b30=n_b30,
        top1_pct=round(top1_pct, 4),
        bundle_buyers_b1=bundle_buyers_b1,
        velocity_b3_to_b10=velocity_count,
        dev_sold=state.dev_sold,
        dev_sold_block=state.dev_sold_block_offset,
    )
