from __future__ import annotations

import enum

import pytest

from ledger_core.ledger.errors import InvalidTransition
from ledger_core.ledger.state_machine import StateMachine


class Order(enum.StrEnum):
    NEW = "new"
    PAID = "paid"
    REFUNDED = "refunded"


class Other(enum.StrEnum):
    X = "x"


ORDER = StateMachine({Order.NEW: {Order.PAID}, Order.PAID: {Order.REFUNDED}, Order.REFUNDED: set()})


class Obj:
    state = Order.NEW


def test_advance_and_terminal() -> None:
    o = Obj()
    ORDER.advance(o, Order.PAID)
    ORDER.advance(o, Order.REFUNDED)
    assert ORDER.is_terminal(o.state) and ORDER.terminal_states == {Order.REFUNDED}
    with pytest.raises(InvalidTransition):
        ORDER.advance(o, Order.PAID)


def test_rejects_skips_and_foreign_states() -> None:
    assert not ORDER.can(Order.NEW, Order.REFUNDED)
    assert not ORDER.can(Order.NEW, Other.X)  # type: ignore[arg-type]


def test_table_must_be_complete() -> None:
    with pytest.raises(ValueError):
        StateMachine({Order.NEW: {Order.PAID}})
