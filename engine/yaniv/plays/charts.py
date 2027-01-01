"""Reads price charts minute by minute, and buys while the whole market leans up. No model is involved.

Most of the time a market is in balance: buyers and sellers agree on a price, and whatever leaves it comes back. Trades
paid only while the market as a whole was out of balance, and until it came back. So all charts together say how far the
market leans away from its three balance points of the day: the average price that was paid, yesterday's close and
today's open.

Every half hour it looks at each large index fund. While the market leans up clearly and the fund itself is well above
yesterday's close, it buys, and it sells when the lean is gone. Which minute of the half hour it looks at decides a lot
by luck, so there are three clocks, ten minutes apart, each with its own part of the money. It never sells anything that
it does not own.

An earlier version also waited for prices to break through support, resistance and the shapes of the books. On eight
years that made no more than this, with three times as many rules. Nothing here looks at a later minute, so a replay of a
past day decides exactly as Mock did on that day.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

MINUTES = 390
FIELDS = ("o", "h", "l", "c", "v", "vw")  # of each minute
RANGE_DAYS = 14  # that say how far a chart usually moves in a day
NEEDS_DAYS = RANGE_DAYS + 1  # days before the first one that it can trade
SPLIT = 0.3  # a night that moves a price this much is a split
FUNDS = ("SPY", "QQQ", "SMH", "XLK")  # large index funds. They cost least to trade, and move as the market leans
EVERY = 30  # minutes between two looks
CLOCKS = (0, 10, 20)  # minutes after the full and the half hour
PLACES = len(FUNDS) * len(CLOCKS)  # equal parts of the money, one for each fund and clock
FIRST, LAST = 30, 354  # it buys between these minutes of the day
END = 374  # everything is sold at 15:44, before the night strategy has to order
NEEDS = 0.4  # how far the market must lean up
LEAVES = 0.2  # when it leans less than this, everything is sold
LEAD = 0.4  # × its usual range of a day, by which a fund itself must be above yesterday's close
WRONG = 0.5  # × the usual range of a day. A trade that loses this much is closed, wherever the market leans
STYLE = "charts"  # under what its days and trades are saved


@dataclass
class Chart:
    """One market."""

    ranges: list[float] = field(default_factory=list)  # of the last days
    days: int = 0
    close: float = 0.0  # of the day before
    price: float = 0.0
    open: float = 0.0
    balance: float = 0.0  # the average price paid today
    high: float = 0.0
    low: float = 0.0
    usual: float = 0.0  # the range of a usual day, as a part of the price
    ready: bool = False
    split: bool = False
    _usd: float = 0.0
    _shares: float = 0.0

    def begin(self, open_: float) -> None:
        """A new day."""
        if self.days:
            self.ranges = [*self.ranges, self.high / self.low - 1][-RANGE_DAYS:]
            self.close = self.price
        self.split = bool(self.close) and abs(open_ / self.close - 1) > SPLIT
        self.ready = len(self.ranges) == RANGE_DAYS
        self.usual = sum(self.ranges) / len(self.ranges) if self.ranges else 0.02
        self.days += 1
        self.open = self.price = self.high = self.low = self.balance = open_
        self._usd = self._shares = 0.0

    def add(self, o: float, h: float, l: float, c: float, v: float, vw: float) -> None:  # noqa: E741
        """One finished minute."""
        self.price = c
        self.high, self.low = max(self.high, h), min(self.low, l)
        self._usd += vw * v
        self._shares += v
        if self._shares:
            self.balance = self._usd / self._shares

    @property
    def moved(self) -> float:
        """How far it is from yesterday's close, in usual ranges of a day."""
        return (self.price / self.close - 1) / self.usual if self.close and not self.split else 0.0

    @property
    def leans(self) -> float | None:
        """How far it is out of balance, from -1 to 1. Half of it is on which side of its three balance points it is, and
        half how far it has moved since yesterday."""
        if not self.close or self.split:
            return None
        p = self.price
        sides = sum(1 if p > x else -1 if p < x else 0 for x in (self.balance, self.close, self.open)) / 3
        return (sides + max(-1.0, min(1.0, self.moved))) / 2

    @property
    def points(self) -> int:
        """1 while it is above all of its balance points, -1 while it is below all."""
        if not self.close or self.split:
            return 0
        points = self.balance, self.close, self.open
        return 1 if self.price > max(points) else -1 if self.price < min(points) else 0


@dataclass
class Trade:
    market: str
    clock: int
    lean: float  # of the market, when it was decided
    enter: int = 0  # the minute at whose first price it was bought
    entry: float = 0.0
    stop: float = 0.0
    leave: int | None = None
    exit: float | None = None
    why: str = ""  # "end", "wrong", "balance" or "stopped"

    def row(self) -> list[Any]:
        """As it is written down."""
        return [self.market, self.enter, self.leave, self.entry, self.exit, self.why, self.lean]


class Reader:
    """All charts of one day side by side."""

    def __init__(self, markets: tuple[str, ...]):
        self.charts = {m: Chart() for m in markets}
        self.markets: list[str] = []  # that have prices today
        self.lean = 0.0  # how far the market is out of balance: the average of all charts

    def begin(self, opens: dict[str, float]) -> None:
        for m, o in opens.items():
            self.charts[m].begin(o)
        self.markets, self.lean = [m for m in self.charts if m in opens], 0.0

    def add(self, bars: dict[str, tuple[float, ...]]) -> None:
        """One finished minute of all charts."""
        for m in self.markets:
            self.charts[m].add(*bars[m])
        way = [x for m in self.markets if (x := self.charts[m].leans) is not None]
        self.lean = sum(way) / len(way) if way else 0.0


class Desk:
    """The trades of one day that follow from the charts."""

    def __init__(self, reader: Reader):
        self.reader = reader
        self.begin()

    def begin(self) -> None:
        self.open: dict[tuple[str, int], Trade] = {}  # for each fund and clock
        self.done: list[Trade] = []
        self.stopped = False  # by the kill switch: what is open is sold, and nothing is bought any more
        self._in: list[Trade] = []  # decided, and done at the first price of the next minute
        self._out: list[tuple[tuple[str, int], str]] = []

    def add(self, minute: int, bars: dict[str, tuple[float, ...]]) -> None:
        """Decide after the charts have read this minute. What the minute before decided happens at its first price."""
        for key, why in self._out:
            t = self.open.pop(key)
            t.leave, t.exit, t.why = minute, bars[t.market][0], why
            self.done.append(t)
        for t in self._in:
            t.enter, t.entry = minute, bars[t.market][0]
            t.stop = t.entry * (1 - WRONG * self.reader.charts[t.market].usual)
            self.open[t.market, t.clock] = t
        self._in, self._out = [], []
        for key, t in self.open.items():
            if why := self._leaves(t, minute):
                self._out.append((key, why))
        if self.stopped or not FIRST - 1 <= minute < LAST or self.reader.lean < NEEDS:
            return
        for clock in CLOCKS:
            if (minute + 1 - clock) % EVERY == 0:
                self._in += [Trade(m, clock, round(self.reader.lean, 2)) for m in FUNDS if (m, clock) not in self.open and self._wants(m)]

    def _wants(self, market: str) -> bool:
        c = self.reader.charts.get(market)
        return c is not None and market in self.reader.markets and c.ready and c.moved >= LEAD

    def _leaves(self, t: Trade, minute: int) -> str | None:
        if minute >= END - 1:
            return "end"
        if self.stopped:
            return "stopped"
        if self.reader.charts[t.market].price < t.stop:
            return "wrong"
        return "balance" if self.reader.lean < LEAVES else None


def day(reader: Reader, bars: dict[str, list[tuple[float, ...]]], desk: Desk | None = None) -> list[Trade]:
    """A whole past day: for each market 390 minutes of o, h, l, c, v, vw. Without a desk the charts are only read."""
    reader.begin({m: rows[0][0] for m, rows in bars.items()})
    if desk:
        desk.begin()
    for minute in range(MINUTES):
        now = {m: rows[minute] for m, rows in bars.items()}
        reader.add(now)
        if desk:
            desk.add(minute, now)
    return desk.done if desk else []
