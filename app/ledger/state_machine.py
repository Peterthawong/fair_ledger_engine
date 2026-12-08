"""Explicit state machines for rounds and bets.

Every state change goes through :func:`advance`, so an illegal jump (e.g. settling an OPEN
round, or settling the same bet twice) raises instead of silently corrupting money flow.
"""

from __future__ import annotations

import enum
from typing import Protocol, TypeVar

from .errors import InvalidTransition


class RoundState(str, enum.Enum):
    OPEN = "open"  # commitment published, accepting bets
    LOCKED = "locked"  # no more bets, client seed fixed
    SETTLED = "settled"  # server seed revealed, bets paid out
    CANCELLED = "cancelled"  # all bets refunded


class BetState(str, enum.Enum):
    PLACED = "placed"
    WON = "won"
    LOST = "lost"
    REFUNDED = "refunded"


ROUND_TRANSITIONS: dict[RoundState, frozenset[RoundState]] = {
    RoundState.OPEN: frozenset({RoundState.LOCKED, RoundState.CANCELLED}),
    RoundState.LOCKED: frozenset({RoundState.SETTLED, RoundState.CANCELLED}),
    RoundState.SETTLED: frozenset(),
    RoundState.CANCELLED: frozenset(),
}

BET_TRANSITIONS: dict[BetState, frozenset[BetState]] = {
    BetState.PLACED: frozenset({BetState.WON, BetState.LOST, BetState.REFUNDED}),
    BetState.WON: frozenset(),
    BetState.LOST: frozenset(),
    BetState.REFUNDED: frozenset(),
}

S = TypeVar("S", RoundState, BetState)


class HasState(Protocol[S]):  # pragma: no cover - typing helper
    state: S


def can_transition(current: S, new: S) -> bool:
    table = ROUND_TRANSITIONS if isinstance(current, RoundState) else BET_TRANSITIONS
    if type(current) is not type(new):
        return False
    return new in table[current]  # type: ignore[index]


def ensure_transition(current: S, new: S) -> None:
    if not can_transition(current, new):
        raise InvalidTransition(
            f"cannot move from {current.value!r} to {new.value!r}",
            current=current.value,
            requested=new.value,
        )


def advance(obj: HasState[S], new: S) -> None:
    ensure_transition(obj.state, new)
    obj.state = new


def is_terminal(state: RoundState | BetState) -> bool:
    table = ROUND_TRANSITIONS if isinstance(state, RoundState) else BET_TRANSITIONS
    return not table[state]  # type: ignore[index]
