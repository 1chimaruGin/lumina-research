"""
launch_health_v2.py — corrected per-token launch-health scoring.

v2 changes (per research/2026-05-01_launch_health_findings.md):
  1. ADDITIVE component combination, not multiplicative — multiplication washes out signal
  2. Distribution score INVERTED — concentrated holders correlate with PUMPS (whale interest), not rugs
  3. Bundle score DROPPED — wasn't discriminating in backtest
  4. Weights re-tuned: holders+velocity get more weight (they had AUC ~0.93)
  5. Hard veto on dev_sell still active
"""
import math
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class TokenStateV2:
    token_addr: str
    dev_wallet: str
    create_block: int
    non_dev_buyers_b3: set = field(default_factory=set)
    non_dev_buyers_b10: set = field(default_factory=set)
    non_dev_buyers_b30: set = field(default_factory=set)
    balances: dict = field(default_factory=dict)  # actor → net token balance
    dev_sold: bool = False
    dev_sold_block_offset: Optional[int] = None
    total_supply: float = 1_000_000_000.0
    last_event_offset: int = 0


def update_state_v2(s: TokenStateV2, *, block, log_index, is_buy, actor, quote_in, tokens_out):
    actor = actor.lower()
    offset = block - s.create_block
    s.last_event_offset = max(s.last_event_offset, offset)
    is_dev = (actor == s.dev_wallet.lower())
    if is_dev and not is_buy:
        s.dev_sold = True
        if s.dev_sold_block_offset is None:
            s.dev_sold_block_offset = offset
    if is_buy and not is_dev:
        if offset <= 3:  s.non_dev_buyers_b3.add(actor)
        if offset <= 10: s.non_dev_buyers_b10.add(actor)
        if offset <= 30: s.non_dev_buyers_b30.add(actor)
    if is_buy:
        s.balances[actor] = s.balances.get(actor, 0) + tokens_out
    else:
        s.balances[actor] = s.balances.get(actor, 0) - tokens_out


def _sigmoid(x):
    return 1.0 / (1.0 + math.exp(-x)) if -50 < x < 50 else (0.0 if x < 0 else 1.0)


@dataclass
class HealthScoreV2:
    holders_score: float
    velocity_score: float
    concentration_score: float    # NOTE: inverted — high concentration = good
    dev_sell_score: float
    combined: float
    n_holders_b3: int
    n_holders_b10: int
    n_holders_b30: int
    velocity_b3_to_b10: int
    top1_pct: float
    dev_sold: bool
    dev_sold_block: Optional[int]


# v2 weights (additive). Holders + velocity dominate because they had AUC ~0.93
W2_HOLDERS       = 0.45
W2_VELOCITY      = 0.30
W2_CONCENTRATION = 0.10  # inverted, lower weight because AUC was 0.40 (weak)
W2_DEV_SELL      = 0.15  # but ALSO acts as a hard veto


def score_v2(s: TokenStateV2) -> HealthScoreV2:
    n_b3  = len(s.non_dev_buyers_b3)
    n_b10 = len(s.non_dev_buyers_b10)
    n_b30 = len(s.non_dev_buyers_b30)

    # 1. holders: sigmoid centered at 5 buyers in 10 blocks
    holders_score = _sigmoid((n_b10 - 5) / 3.0)

    # 2. velocity: new buyers in blocks 4-10 vs first 3
    velocity_count = max(0, n_b10 - n_b3)
    velocity_score = min(1.0, velocity_count / 8.0)

    # 3. concentration (INVERTED): top-1 holder % is GOOD up to a point
    # Single big buyer signals smart-money interest. Pure retail = no catalyst.
    top1_tokens = max(s.balances.values(), default=0)
    top1_pct = (top1_tokens / s.total_supply / 1e18) if s.total_supply > 0 else 0
    if top1_pct < 0.02:
        concentration_score = 0.3   # too diffuse, no whale interest
    elif top1_pct < 0.10:
        concentration_score = 1.0   # ideal: one whale 2-10%
    elif top1_pct < 0.30:
        concentration_score = 0.7   # over-concentrated, slight risk
    else:
        concentration_score = 0.2   # rug pattern: dev or whale holds majority

    # 4. dev sell: hard veto if dev sells in first 134 blocks
    dev_sell_score = 0.0 if s.dev_sold else 1.0

    combined = (
        W2_HOLDERS       * holders_score
      + W2_VELOCITY      * velocity_score
      + W2_CONCENTRATION * concentration_score
      + W2_DEV_SELL      * dev_sell_score
    )
    # Hard vetoes
    if s.dev_sold and (s.dev_sold_block_offset or 0) <= 134:
        combined = 0.0

    return HealthScoreV2(
        holders_score=round(holders_score, 4),
        velocity_score=round(velocity_score, 4),
        concentration_score=round(concentration_score, 4),
        dev_sell_score=round(dev_sell_score, 4),
        combined=round(combined, 4),
        n_holders_b3=n_b3,
        n_holders_b10=n_b10,
        n_holders_b30=n_b30,
        velocity_b3_to_b10=velocity_count,
        top1_pct=round(top1_pct, 4),
        dev_sold=s.dev_sold,
        dev_sold_block=s.dev_sold_block_offset,
    )
