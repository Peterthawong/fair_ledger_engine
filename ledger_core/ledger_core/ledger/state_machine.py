"""Generic finite state machine used by modules (rounds, bets, markets, orders, ...).

Every state change goes through :meth:`StateMachine.advance`, so an illegal jump (e.g. settling
something twice) raises :class:`InvalidTransition` instead of silently corrupting money flow.

    class OrderState(StrEnum):
        NEW = "new"; PAID = "paid"; REFUNDED = "refunded"

    ORDER = StateMachine({OrderState.NEW: {OrderState.PAID}, OrderState.PAID: {OrderState.REFUNDED},
                          OrderState.REFUNDED: set()})
    ORDER.advance(order, OrderState.PAID)
"""

from __future__ import annotations

import enum
from collections.abc import Iterable, Mapping
from typing import Any, Generic, TypeVar

from .errors import InvalidTransition

S = TypeVar("S", bound=enum.Enum)


class StateMachine(Generic[S]):
    def __init__(self, transitions: Mapping[S, Iterable[S]]) -> None:
        self.transitions: dict[S, frozenset[S]] = {k: frozenset(v) for k, v in transitions.items()}
        states = set(self.transitions)
        if not states:
            raise ValueError("state machine needs at least one state")
        self.enum_type = type(next(iter(states)))
        if states != set(self.enum_type):
            missing = set(self.enum_type) - states
            raise ValueError(f"transition table must list every state (missing: {missing})")
        for targets in self.transitions.values():
            if not targets <= states:
                raise ValueError("transition targets must be states of the same enum")

    def can(self, current: S, new: S) -> bool:
        return isinstance(new, self.enum_type) and new in self.transitions.get(current, frozenset())

    def ensure(self, current: S, new: S) -> None:
        if not self.can(current, new):
            raise InvalidTransition(
                f"cannot move from {getattr(current, 'value', current)!r} to {getattr(new, 'value', new)!r}",
                current=getattr(current, "value", str(current)),
                requested=getattr(new, "value", str(new)),
            )

    def advance(self, obj: Any, new: S, attr: str = "state") -> None:
        self.ensure(getattr(obj, attr), new)
        setattr(obj, attr, new)

    def is_terminal(self, state: S) -> bool:
        return not self.transitions[state]

    @property
    def terminal_states(self) -> frozenset[S]:
        return frozenset(s for s, t in self.transitions.items() if not t)
