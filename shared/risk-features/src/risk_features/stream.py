"""Calculates `Past` for a long list of transfers in the order of time, as training needs it.

The Risk Service asks its database the same questions. `services/risk-service/tests/test_features.py` compares both.
"""

from collections import Counter, deque
from collections.abc import Callable, Hashable
from typing import NamedTuple

from risk_features.past import DAY, HOUR, YEAR, Past


class Transfer(NamedTuple):
    at: int
    source: Hashable  # None for money from outside
    destination: Hashable
    cents: int
    paid: bool  # otherwise refused. Training knows only finished transfers


class _Window:
    """The transfers of the last `length` microseconds. `count` adds (+1) and removes (-1) each of them once."""

    __slots__ = ("_count", "_items", "_length")

    def __init__(self, length: int, count: Callable[[Transfer, int], None]) -> None:
        self._length, self._count = length, count
        self._items: deque[Transfer] = deque()

    def add(self, transfer: Transfer) -> None:
        self._items.append(transfer)
        self._count(transfer, 1)

    def forget(self, now: int) -> None:
        while self._items and self._items[0].at <= now - self._length:
            self._count(self._items.popleft(), -1)


class _Account:
    def __init__(self) -> None:
        self.last: int | None = None
        self.sent_1h = self.refused_1h = self.value_1h = self.sent_24h = self.value_24h = self.received_1h = 0
        self.paid = self.paid_value = self.paid_squares = self.paid_year = 0
        self.hours = [0] * 24
        self.recipients: Counter[Hashable] = Counter()
        self.senders: Counter[Hashable] = Counter()
        self.outgoing = [_Window(HOUR, self._hour), _Window(DAY, self._day)]
        self.outgoing_paid = [_Window(30 * DAY, self._month), _Window(YEAR, self._year)]
        self.incoming = [_Window(HOUR, self._received), _Window(DAY, self._sender)]

    def _hour(self, t: Transfer, sign: int) -> None:
        self.sent_1h += sign
        if t.paid:
            self.value_1h += sign * t.cents
        else:
            self.refused_1h += sign

    def _day(self, t: Transfer, sign: int) -> None:
        self.sent_24h += sign
        if t.paid:
            self.value_24h += sign * t.cents

    def _month(self, t: Transfer, sign: int) -> None:
        self.paid += sign
        self.paid_value += sign * t.cents
        self.paid_squares += sign * t.cents * t.cents

    def _year(self, t: Transfer, sign: int) -> None:
        self.paid_year += sign
        self.hours[t.at % DAY // HOUR] += sign
        _change(self.recipients, t.destination, sign)

    def _received(self, t: Transfer, sign: int) -> None:
        self.received_1h += sign * t.cents

    def _sender(self, t: Transfer, sign: int) -> None:
        _change(self.senders, t.source, sign)

    def forget(self, now: int) -> None:
        for window in (*self.outgoing, *self.outgoing_paid, *self.incoming):
            window.forget(now)


def _change(counter: Counter[Hashable], key: Hashable, sign: int) -> None:
    counter[key] += sign
    if not counter[key]:
        del counter[key]


class Stream:
    """`past` asks and `add` tells. Times must not go backwards."""

    def __init__(self) -> None:
        self._accounts: dict[Hashable, _Account] = {}
        self._opened: dict[Hashable, int] = {}
        self._waiting: deque[Transfer] = deque()  # transfers of the same moment do not know each other

    def open(self, account: Hashable, at: int) -> None:
        self._opened[account] = at

    def add(self, transfer: Transfer) -> None:
        if self._waiting and transfer.at < self._waiting[-1].at:
            raise ValueError("the transfers are not in the order of time")
        self._waiting.append(transfer)

    def past(self, at: int, source: Hashable, destination: Hashable) -> Past:
        while self._waiting and self._waiting[0].at < at:
            self._tell(self._waiting.popleft())
        sender, recipient = self._account(source), self._account(destination)
        sender.forget(at)
        recipient.forget(at)
        return Past(
            sent_1h=sender.sent_1h,
            sent_24h=sender.sent_24h,
            refused_1h=sender.refused_1h,
            value_1h=sender.value_1h,
            value_24h=sender.value_24h,
            paid_30d=sender.paid,
            paid_value_30d=sender.paid_value,
            paid_squares_30d=sender.paid_squares,
            paid_year=sender.paid_year,
            paid_same_hour=sender.hours[at % DAY // HOUR],
            known_recipient=destination in sender.recipients,
            received_1h=sender.received_1h,
            senders_24h=len(recipient.senders),
            last_activity=sender.last if sender.last is not None and sender.last > at - YEAR else None,
            opened=self._opened.get(source),
        )

    def _account(self, name: Hashable) -> _Account:
        found = self._accounts.get(name)
        if found is None:
            found = self._accounts[name] = _Account()
        return found

    def _tell(self, t: Transfer) -> None:
        sender, recipient = self._account(t.source), self._account(t.destination)
        sender.last = recipient.last = t.at
        for window in sender.outgoing:
            window.add(t)
        if t.paid:
            for window in sender.outgoing_paid:
                window.add(t)
            for window in recipient.incoming:
                window.add(t)
