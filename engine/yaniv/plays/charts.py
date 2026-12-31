"""Reads price charts the way a trader does, minute by minute, and decides from what it sees. No model is involved.

It follows every chart's turning points (its highs and lows), and from them the prices that matter: old tops and bottoms,
yesterday's high and low, the range of the first half hour, and the necklines of double bottoms, head and shoulders and
triangles. The balance point of the day is the average price that was paid. A trade opens when a price breaks through
one of these, but only while nearly all charts point the same way. That last condition is what made the difference on
ten years of prices: without it, breaks made nothing.

What matters is worked out ahead, when a chart turns. A new minute is then only compared with it, which takes
microseconds. Nothing here looks at a later minute, so a replay of a past day decides exactly as Mock did on that day.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

MINUTES = 390
FIELDS = ("o", "h", "l", "c", "v", "vw")  # of each minute
TURN = 0.4  # × the usual range of a day. A move back by this much makes a high or a low a turning point
RANGE_DAYS = 14  # that say how far a chart usually moves in a day
LOOK_BACK = 5  # days whose turning points still count
KEEP = 60  # turning points
RIPE = 30  # minutes until a turning point is a level that can be broken
AGAIN = 30  # minutes until the same kind of break counts again
OPENING = 30  # minutes of the opening range
FIRST, LAST = 60, 330  # it opens trades between these minutes of the day
END = 380  # and closes everything at 15:50
AGREE = 0.8  # of the charts, those that point one way less those that point the other
PLACES = 4  # trades at the same time, each with the same part of the money
SPLIT = 0.3  # a night that moves a price this much is a split
NEEDS = RANGE_DAYS + 1  # days before the first one that it can trade

# What can be broken, the clearest shape first
KINDS = {
    "shoulders": ("head and shoulders", "broke the neckline of an upside-down head and shoulders", "broke the neckline of a head and shoulders"),
    "double": ("double top or bottom", "rose out of a double bottom", "fell out of a double top"),
    "triangle": ("triangle", "rose out of a triangle", "fell out of a triangle"),
    "yesterday": ("yesterday's high or low", "rose above yesterday's high", "fell below yesterday's low"),
    "opening": ("opening range", "rose above the range of the first half hour", "fell below the range of the first half hour"),
    "level": ("support or resistance", "broke through resistance", "broke through support"),
}
RANK = {k: i for i, k in enumerate(KINDS)}


@dataclass(slots=True)
class Turn:
    price: float
    at: int  # minutes since the first day that was read
    side: int  # 1 is a high, -1 a low


@dataclass(slots=True)
class Break:
    """A price that was broken. `stop` is where the chart would prove it wrong."""

    kind: str
    side: int
    level: float
    stop: float


@dataclass
class Chart:
    """One market. Prices are multiplied by the side, so that everything is written once, for a rise."""

    turns: list[Turn] = field(default_factory=list)
    ranges: list[float] = field(default_factory=list)  # of the last days
    days: int = 0
    close: float = 0.0  # of the day before
    price: float = 0.0
    minute: int = -1
    balance: float = 0.0  # the average price paid today
    high: float = 0.0
    low: float = 0.0
    turn: float = 0.0  # how far a move must go back, as a price
    ready: bool = False
    split: bool = False
    _way: int = 0
    _end: float = 0.0  # the extreme since the last turning point
    _end_at: int = 0
    _usd: float = 0.0
    _shares: float = 0.0
    _levels: dict[int, list[tuple[float, int, str, float]]] = field(default_factory=dict)  # for each side, what can be broken: price, from when on, kind, stop
    _fixed: dict[int, list[tuple[float, int, str, float]]] = field(default_factory=dict)
    _said: dict[tuple[str, int], int] = field(default_factory=dict)

    def begin(self, open_: float) -> None:
        """A new day."""
        if self.days:
            self.ranges = [*self.ranges, self.high / self.low - 1][-RANGE_DAYS:]
            self.close = self.price
        self.split = bool(self.close) and abs(open_ / self.close - 1) > SPLIT
        if self.split:
            self.turns, self._way = [], 0
        self.ready = len(self.ranges) == RANGE_DAYS
        self.turn = TURN * sum(self.ranges) / len(self.ranges) * open_ if self.ranges else TURN * 0.02 * open_
        first = self.days * MINUTES
        self.turns = [t for t in self.turns if t.at >= first - LOOK_BACK * MINUTES][-KEEP:]
        self._fixed = {1: [], -1: []}
        if self.close and not self.split:
            for side, y in ((1, self.high), (-1, self.low)):
                self._fixed[side].append((y * side, 0, "yesterday", y * side - 0.5 * self.turn))
        self.days += 1
        self.minute, self.price, self.high, self.low = -1, open_, open_, open_
        self._usd = self._shares = 0.0
        self.balance = open_
        self._said = {}
        self._prepare()

    def add(self, minute: int, o: float, h: float, l: float, c: float, v: float, vw: float) -> list[Break]:  # noqa: E741
        """One finished minute, and what it broke."""
        before, now = self.price, (self.days - 1) * MINUTES + minute
        if minute == 0:
            before = o
        self.price, self.minute = c, minute
        self.high, self.low = max(self.high, h), min(self.low, l)
        self._usd += vw * v
        self._shares += v
        if self._shares:
            self.balance = self._usd / self._shares
        if self._turned(now, h, l, c):
            self._prepare()
        if minute == OPENING - 1:
            middle = (self.high + self.low) / 2
            self._fixed[1].append((self.high, 0, "opening", middle))
            self._fixed[-1].append((-self.low, 0, "opening", -middle))
            self._prepare()
        if not FIRST - 1 <= minute < LAST or not self.ready:
            return []
        out = []
        for side in (1, -1):
            was, is_ = before * side, c * side
            if is_ <= was:
                continue
            for level, ripe, kind, stop in self._levels[side]:
                if level >= is_:
                    break  # sorted, so nothing further is broken
                if level >= was and now >= ripe and minute - self._said.get((kind, side), -AGAIN) >= AGAIN:
                    self._said[kind, side] = minute
                    out.append(Break(kind, side, level * side, min(stop, is_ - 0.05 * self.turn) * side))
        return out

    def _turned(self, now: int, h: float, l: float, c: float) -> bool:  # noqa: E741
        """Follow the extreme since the last turning point. When the price is far enough back from it, it is one itself."""
        if self._way == 0:
            self._way, self._end, self._end_at = 1, h, now
        side = self._way
        far, back = (h, l) if side > 0 else (-l, -h)
        if far >= self._end * side:
            self._end, self._end_at = far * side, now
            back = c * side  # which came first within this minute is not known, so only the close counts
        if back > self._end * side - self.turn:
            return False
        self.turns.append(Turn(self._end, self._end_at, side))
        del self.turns[:-KEEP]
        self._way, self._end, self._end_at = -side, l if side > 0 else h, now
        return True

    def _prepare(self) -> None:
        """What can be broken from here on, in the order in which a move would reach it."""
        for side in (1, -1):
            out = list(self._fixed[side])
            out += [(t.price * side, t.at + RIPE, "level", t.price * side - 0.5 * self.turn) for t in self.turns if t.side == side]
            out += self._shapes(side)
            self._levels[side] = sorted(out)

    def _shapes(self, side: int) -> list[tuple[float, int, str, float]]:
        """The shapes whose last turning point is a low, seen from below their neckline. For a fall, everything is upside down."""
        t = self.turns
        if len(t) < 5 or t[-1].side != -side:
            return []
        low3, top2, low2, top1, low1 = (x.price * side for x in t[-1:-6:-1])
        out = []
        tall = top2 - min(low3, low2)
        if abs(low3 - low2) < 0.25 * tall and tall > 1.5 * self.turn:
            out.append((top2, 0, "double", low3))
        neck = max(top2, top1)
        tall = neck - low2
        if low2 < low3 - 0.2 * tall and low2 < low1 - 0.2 * tall and abs(low3 - low1) < 0.35 * tall and abs(top2 - top1) < 0.35 * tall:
            out.append((neck, 0, "shoulders", low3))
        if top2 < top1 and low3 > low2:
            out.append((top2, 0, "triangle", low3))
        return out

    @property
    def points(self) -> int:
        """1 while it is above both its balance point and yesterday's close, -1 while it is below both."""
        if not self.close or self.split:
            return 0
        return 1 if self.price > self.balance and self.price > self.close else -1 if self.price < self.balance and self.price < self.close else 0

    def seen(self) -> dict[str, Any]:
        """What is drawn over the chart of today."""
        first = (self.days - 1) * MINUTES
        near = {side: next((p * side for p, ripe, _, _ in self._levels.get(side, []) if p > self.price * side and ripe <= first + self.minute), None) for side in (1, -1)}
        return {"price": self.price, "balance": self.balance, "points": self.points, "above": near[1], "below": near[-1],
                "turns": [{"minute": t.at - first, "price": t.price, "side": t.side} for t in self.turns if t.at >= first]}


@dataclass
class Trade:
    market: str
    side: int
    kind: str
    enter: int  # the minute at whose first price it was opened
    entry: float
    level: float
    stop: float
    agree: float
    leave: int | None = None
    exit: float | None = None
    why: str = ""  # "end", "wrong", "charts" or "stopped"


class Desk:
    """All charts of one day side by side, and the trades that follow from them."""

    def __init__(self, charts: dict[str, Chart]):
        self.charts = charts  # in the order in which they get a place
        self.open: dict[str, Trade] = {}
        self.done: list[Trade] = []
        self.agree = 0.0
        self.stopped = False  # by the kill switch: what is open is closed, and nothing is opened any more
        self._in: list[Trade] = []  # decided, and done at the first price of the next minute
        self._out: list[tuple[str, str]] = []

    def begin(self, opens: dict[str, float]) -> None:
        self.open, self.done, self._in, self._out, self.agree, self.stopped = {}, [], [], [], 0.0, False
        for m, o in opens.items():
            self.charts[m].begin(o)
        self.markets = [m for m in self.charts if m in opens]

    def add(self, minute: int, bars: dict[str, tuple[float, ...]]) -> None:
        """One finished minute of all charts. What the minute before decided happens at its first price."""
        for m, why in self._out:
            t = self.open.pop(m)
            t.leave, t.exit, t.why = minute, bars[m][0], why
            self.done.append(t)
        for t in self._in:
            t.enter, t.entry = minute, bars[t.market][0]
            self.open[t.market] = t
        self._in, self._out = [], []
        broken = [(m, b) for m in self.markets for b in self.charts[m].add(minute, *bars[m])]
        way = [self.charts[m].points for m in self.markets]
        self.agree = sum(way) / len(way) if way else 0.0
        for m, t in self.open.items():
            if minute >= END - 1 or self.stopped:
                self._out.append((m, "end" if minute >= END - 1 else "stopped"))
            elif (self.charts[m].price - t.stop) * t.side < 0:
                self._out.append((m, "wrong"))
            elif self.agree * t.side < 0:
                self._out.append((m, "charts"))
        free = PLACES - len(self.open) + len(self._out)
        if not broken or free <= 0 or self.stopped or minute >= LAST:
            return
        for m, b in sorted(broken, key=lambda x: RANK[x[1].kind]):  # the sort keeps the order of the markets
            if free and b.side * self.agree >= AGREE and m not in self.open and all(t.market != m for t in self._in):
                self._in.append(Trade(m, b.side, b.kind, minute + 1, 0.0, b.level, b.stop, round(self.agree, 2)))
                free -= 1


def day(desk: Desk, bars: dict[str, list[tuple[float, ...]]]) -> list[Trade]:
    """A whole past day: for each market 390 minutes of o, h, l, c, v, vw."""
    desk.begin({m: rows[0][0] for m, rows in bars.items()})
    for minute in range(MINUTES):
        desk.add(minute, {m: rows[minute] for m, rows in bars.items()})
    return desk.done
