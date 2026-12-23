"""Values that follow one request or event through the code."""

from contextvars import ContextVar
from uuid import UUID, uuid4

_correlation: ContextVar[UUID | None] = ContextVar("correlation_id", default=None)
in_transaction: ContextVar[bool] = ContextVar("in_transaction", default=False)


def correlation_id() -> UUID:
    value = _correlation.get()
    if value is None:
        value = uuid4()
        _correlation.set(value)
    return value


def set_correlation_id(value: UUID) -> None:
    _correlation.set(value)


def parse_correlation_id(text: str | None) -> UUID:
    """Accept a valid UUID from a caller, otherwise create one."""
    try:
        return UUID(text) if text else uuid4()
    except ValueError:
        return uuid4()


class NetworkCallInTransaction(RuntimeError):
    """A remote call was attempted while a database transaction was open (Blueprint 2.4)."""


def forbid_open_transaction() -> None:
    if in_transaction.get():
        raise NetworkCallInTransaction("close the database transaction before calling another service")
