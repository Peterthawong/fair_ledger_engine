"""Domain errors shared by ledger / engine / gateway. The gateway maps them to HTTP responses."""

from __future__ import annotations


class DomainError(Exception):
    status_code: int = 400
    code: str = "domain_error"

    def __init__(self, message: str | None = None, **details: object) -> None:
        super().__init__(message or self.code)
        self.message = message or self.code
        self.details = details


class NotFound(DomainError):
    status_code = 404
    code = "not_found"


class UnbalancedTransaction(DomainError):
    status_code = 422
    code = "unbalanced_transaction"


class CurrencyMismatch(DomainError):
    status_code = 422
    code = "currency_mismatch"


class InsufficientFunds(DomainError):
    status_code = 422
    code = "insufficient_funds"


class IdempotencyConflict(DomainError):
    """Same idempotency key reused with a different request body."""

    status_code = 409
    code = "idempotency_conflict"


class InvalidTransition(DomainError):
    status_code = 409
    code = "invalid_state_transition"


class InvalidRequest(DomainError):
    status_code = 422
    code = "invalid_request"
