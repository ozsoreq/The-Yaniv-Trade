"""The one replaceable module between the engine and a broker.

Calls return immediately. Results come back as `BrokerEvent`s from `drain()`, which the trader reads
once a second, so the same trader works with a pretend broker and with a real one.
"""

from __future__ import annotations

from typing import Protocol

from ..model import BrokerEvent, BrokerPosition, EntryOrder


class Broker(Protocol):
    name: str
    is_real_money: bool

    def submit_entry(self, order: EntryOrder) -> None:
        """Send a limit order with its stop loss and profit target attached."""

    def cancel_entry(self, trade_id: str) -> None:
        """Cancel whatever part of the entry is not filled yet."""

    def amend_stop(self, trade_id: str, stop: float) -> None: ...

    def exit_market(self, trade_id: str, qty: int) -> None:
        """Close `qty` shares now. The stop and target shrink to what is left."""

    def lookup(self, trade_id: str) -> None:
        """Ask what happened to an order by its unique ID. Answers with a `lookup` event."""

    def cancel_all(self) -> None: ...

    def positions(self) -> list[BrokerPosition]:
        """Real positions, as the broker sees them. `trade_id` is None when no order of ours explains one."""

    def history(self, trade_id: str) -> list[BrokerEvent]:
        """After a restart: every fill of this trade that the broker knows, oldest first, and `done` once
        the entry is over. Events given here do not come again from `drain()`."""

    def adopt(self, trade_id: str, p: BrokerPosition) -> None:
        """Treat this position as the engine's own from now on, so that it can be closed."""

    def equity(self) -> float: ...

    def drain(self) -> list[BrokerEvent]: ...
