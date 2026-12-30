"""Keeps the number of trades a day between the two numbers that the owner set.

The hours in which a trade may open are divided evenly over the trades that are still to be made. Once half of such a
share has passed without a trade, the bar for the next one starts to drop. When all of it has passed, any trade that is
expected to gain something is good enough, and soon after that simply the best one there is. So the day waits for good
trades as long as it can afford to, and the weakest ones are taken only when nothing better came along.

At the other end the bar doubles with every trade that comes earlier than the limit allows. That leaves room for the best
moments of the whole day. Otherwise eager settings use up the limit within the first hour.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from .capabilities import Rules
from .clock import Session
from .risk import ALWAYS_ON

EASES = 0.5  # of a share, after which the bar starts to drop
READY = 0.9  # the lower number should be reached after this part of the day, so that a slow last hour does no harm
ROOM = 5  # trades that may come early before the bar rises
OPEN_NY = 34200  # 09:30


def limits(settings: dict[str, Any]) -> tuple[int, int]:
    """The least and the most trades a day, from the settings of the capability. Without it only the always-on limit counts."""
    if not settings["enabled"]:
        return 0, ALWAYS_ON.max_trades_per_day
    return int(settings["at_least"]), min(ALWAYS_ON.max_trades_per_day, int(settings["at_most"]))


def hours(rules: Rules, session: Session, first: int, last: int) -> list[tuple[int, int]]:
    """When this stock may open a trade, from `first` to `last`, without its quiet hours."""
    if not rules.on("quiet_hours"):
        return [(first, last)]
    q, zero = rules.caps["quiet_hours"], session.open_ts - OPEN_NY
    first = max(first, zero + q["_open_until"])
    return [(first, min(last, zero + q["_from"])), (max(first, zero + q["_to"]), last)]


class Pace:
    def __init__(self, spans: Iterable[tuple[int, int]], least: int, most: int):
        self.spans: list[tuple[int, int]] = []
        for a, b in sorted(x for x in spans if x[0] < x[1]):
            if self.spans and a <= self.spans[-1][1]:
                self.spans[-1] = (self.spans[-1][0], max(b, self.spans[-1][1]))
            else:
                self.spans.append((a, b))
        self.total = self.passed(self.spans[-1][1]) if self.spans else 0
        self.least, self.most = least, most

    def passed(self, ts: int) -> int:
        """Seconds of the day's trading hours that are over."""
        return sum(max(0, min(ts, b) - a) for a, b in self.spans)

    def late(self, ts: int, last: int, made: int) -> float:
        """How long the next trade is overdue: 0 right after one, 1 when its share of the time has passed."""
        if made >= self.least or not self.total:
            return 0.0
        since, day = self.passed(last), READY * self.total
        # A day that started late or stood still is not crammed: at most twice the usual speed
        share = max((day - since) / (self.least - made), day / self.least / 2)
        return (self.passed(ts) - since) / share

    def ahead(self, ts: int, made: int) -> float:
        """How many trades too many there are for this time of the day."""
        return max(0.0, made - ROOM - self.most * self.passed(ts) / self.total) if self.total else 0.0


def eased(needed: float, cost: float, late: float) -> float:
    """The expected move that is enough when the next trade is this late."""
    x = (late - EASES) / (1 - EASES)
    return needed * max(0.0, 1 - x) - 2 * cost * max(0.0, x - 1)


def raised(needed: float, cost: float, ahead: float) -> float:
    """The expected move that is needed when trades come too fast."""
    return max(needed, cost / 2) * 2**ahead if ahead else needed
