"""Dice rules: player picks ``target``; wins if ``roll < target`` (roll uniform in 0..9999).

win chance  = target / 10000
multiplier  = (1 - house_edge) / chance      (stored in basis points, 1x = 10000)
payout      = floor(stake * multiplier_bp / 10000)
expected RTP = 1 - house_edge (slightly lower due to flooring)
"""

from __future__ import annotations

from ledger_core.ledger.errors import InvalidRequest

from .rng import ROLL_SPACE

MIN_TARGET = 100  # 1% win chance
MAX_TARGET = 9_500  # 95% win chance
BP = 10_000


def validate_target(target: int) -> None:
    if not MIN_TARGET <= target <= MAX_TARGET:
        raise InvalidRequest(f"target must be between {MIN_TARGET} and {MAX_TARGET}", target=target)


def multiplier_bp(target: int, house_edge_bp: int) -> int:
    validate_target(target)
    # (1 - edge) / (target / ROLL_SPACE), expressed in basis points
    return (BP - house_edge_bp) * ROLL_SPACE // target


def payout_for(stake: int, mult_bp: int) -> int:
    return max(stake, stake * mult_bp // BP)


def is_win(result: int, target: int) -> bool:
    return result < target
