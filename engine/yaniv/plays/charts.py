"""Reads price charts the way a trader does, minute by minute, and decides from what it sees. No model is involved.

It follows every chart's turning points (its highs and lows), and from them the prices that matter: old tops and bottoms,
yesterday's high and low, the range of the first half hour, and the necklines of double bottoms, head and shoulders and
triangles.

Most of the time a market is in balance: buyers and sellers agree on a price, and whatever leaves it comes back. Breaks
made nothing then on ten years of prices. They paid while the market as a whole was out of balance, and until it came
back. So all charts together say how far the market leans away from its three balance points of the day: the average
price that was paid, yesterday's close and today's open. A trade opens when a price breaks through something in the
direction of that lean, and closes when the lean is gone.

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
OPENING = 30  # minutes of the opening range
END = 380  # everything is closed at 15:50
EARLIEST = 5  # minutes after the open, before which nothing counts as broken
PLACES = 4  # trades at the same time, each with the same part of the money
SPLIT = 0.3  # a night that moves a price this much is a split
NEEDS = RANGE_DAYS + 1  # days before the first one that it can trade
WRONG = 0.5  # × the usual range of a day. A trade that loses this much is closed, wherever the market leans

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


@dataclass(frozen=True)
class Style:
    """A way to trade what the charts show."""

    first: int  # it opens trades between these minutes of the day
    last: int
    again: int  # minutes until the same kind of break of a chart counts again
    needs: float  # how far the market must lean in the direction of a break
    leaves: float  # when it leans less than this, the trade is closed
    lead: float  # × its usual range of a day, by which the price itself must be away from yesterday's close
    markets: tuple[str, ...]
    rush: float = 0.0  # × the volume of a usual minute of today, in the minute of the break
    most: int = MINUTES  # trades a day


FUNDS = ("SPY", "QQQ", "SMH", "XLK")  # large index funds. They cost least to trade, and move as the market leans
# The markets in which an order loses less than 0.02% of its price
CHEAP = (*FUNDS, "IWM", "ARKK", "XBI", "NVDA", "TSLA", "AMD", "AAPL", "AMZN", "MSFT", "GOOGL", "MU", "JPM", "C", "WMT", "XOM")

# Each has pretend money of its own. The first waits until the market leans clearly, the second for breaks with at least
# the usual volume, in more markets. The third begins with a small lean and takes every break, so it trades most often
STYLES = {
    "charts": Style(15, 360, 5, needs=0.4, leaves=0.2, lead=0.4, markets=FUNDS),
    "rush": Style(15, 360, 30, needs=0.5, leaves=0.2, lead=0.4, markets=CHEAP, rush=1.0),
    "many": Style(6, 360, 1, needs=0.2, leaves=0.2, lead=0.4, markets=FUNDS, most=50),
}


@dataclass(slots=True)
class Turn:
    price: float
    at: int  # minutes since the first day that was read
    side: int  # 1 is a high, -1 a low


@dataclass(slots=True)
class Break:
    """A price that was broken."""

    kind: str
    side: int
    level: float


@dataclass
class Chart:
    """One market. Prices are multiplied by the side, so that everything is written once, for a rise."""

    turns: list[Turn] = field(default_factory=list)
    ranges: list[float] = field(default_factory=list)  # of the last days
    days: int = 0
    close: float = 0.0  # of the day before
    price: float = 0.0
    minute: int = -1
    open: float = 0.0
    balance: float = 0.0  # the average price paid today
    high: float = 0.0
    low: float = 0.0
    rush: float = 0.0  # the volume of the last minute, against a usual one of today
    usual: float = 0.0  # the range of a usual day, as a part of the price
    turn: float = 0.0  # how far a move must go back, as a price
    ready: bool = False
    split: bool = False
    _way: int = 0
    _end: float = 0.0  # the extreme since the last turning point
    _end_at: int = 0
    _usd: float = 0.0
    _shares: float = 0.0
    _levels: dict[int, list[tuple[float, int, str]]] = field(default_factory=dict)  # for each side, what can be broken: price, from when on, kind
    _fixed: dict[int, list[tuple[float, int, str]]] = field(default_factory=dict)

    def begin(self, open_: float) -> None:
        """A new day."""
        if self.days:
            self.ranges = [*self.ranges, self.high / self.low - 1][-RANGE_DAYS:]
            self.close = self.price
        self.split = bool(self.close) and abs(open_ / self.close - 1) > SPLIT
        if self.split:
            self.turns, self._way = [], 0
        self.ready = len(self.ranges) == RANGE_DAYS
        self.usual = sum(self.ranges) / len(self.ranges) if self.ranges else 0.02
        self.turn = TURN * self.usual * open_
        first = self.days * MINUTES
        self.turns = [t for t in self.turns if t.at >= first - LOOK_BACK * MINUTES][-KEEP:]
        self._fixed = {1: [], -1: []}
        if self.close and not self.split:
            for side, y in ((1, self.high), (-1, self.low)):
                self._fixed[side].append((y * side, 0, "yesterday"))
        self.days += 1
        self.minute, self.open, self.price, self.high, self.low = -1, open_, open_, open_, open_
        self._usd = self._shares = 0.0
        self.balance = open_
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
        self.rush = v * (minute + 1) / self._shares if self._shares else 0.0
        if self._shares:
            self.balance = self._usd / self._shares
        if self._turned(now, h, l, c):
            self._prepare()
        if minute == OPENING - 1:
            self._fixed[1].append((self.high, 0, "opening"))
            self._fixed[-1].append((-self.low, 0, "opening"))
            self._prepare()
        if minute < EARLIEST or not self.ready:
            return []
        out = []
        for side in (1, -1):
            was, is_ = before * side, c * side
            if is_ <= was:
                continue
            for level, ripe, kind in self._levels[side]:
                if level >= is_:
                    break  # sorted, so nothing further is broken
                if level >= was and now >= ripe:
                    out.append(Break(kind, side, level * side))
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
            out += [(t.price * side, t.at + RIPE, "level") for t in self.turns if t.side == side]
            out += self._shapes(side)
            self._levels[side] = sorted(out)

    def _shapes(self, side: int) -> list[tuple[float, int, str]]:
        """The shapes whose last turning point is a low, seen from below their neckline. For a fall, everything is upside down."""
        t = self.turns
        if len(t) < 5 or t[-1].side != -side:
            return []
        low3, top2, low2, top1, low1 = (x.price * side for x in t[-1:-6:-1])
        out = []
        tall = top2 - min(low3, low2)
        if abs(low3 - low2) < 0.25 * tall and tall > 1.5 * self.turn:
            out.append((top2, 0, "double"))
        neck = max(top2, top1)
        tall = neck - low2
        if low2 < low3 - 0.2 * tall and low2 < low1 - 0.2 * tall and abs(low3 - low1) < 0.35 * tall and abs(top2 - top1) < 0.35 * tall:
            out.append((neck, 0, "shoulders"))
        if top2 < top1 and low3 > low2:
            out.append((top2, 0, "triangle"))
        return out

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

    def seen(self) -> dict[str, Any]:
        """What is drawn over the chart of today."""
        first = (self.days - 1) * MINUTES
        near = {side: next((p * side for p, ripe, _ in self._levels.get(side, []) if p > self.price * side and ripe <= first + self.minute), None) for side in (1, -1)}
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
    lean: float  # of the market, when it was decided
    leave: int | None = None
    exit: float | None = None
    why: str = ""  # "end", "wrong", "balance" or "stopped"


class Reader:
    """All charts of one day side by side."""

    def __init__(self, markets: tuple[str, ...]):
        self.charts = {m: Chart() for m in markets}  # in the order in which they get a place
        self.markets: list[str] = []  # that have prices today
        self.lean = 0.0  # how far the market is out of balance: the average of all charts

    def begin(self, opens: dict[str, float]) -> None:
        for m, o in opens.items():
            self.charts[m].begin(o)
        self.markets, self.lean = [m for m in self.charts if m in opens], 0.0

    def add(self, minute: int, bars: dict[str, tuple[float, ...]]) -> list[tuple[str, Break]]:
        """One finished minute of all charts, and what it broke, the clearest shape first."""
        broken = [(m, b) for m in self.markets for b in self.charts[m].add(minute, *bars[m])]
        way = [x for m in self.markets if (x := self.charts[m].leans) is not None]
        self.lean = sum(way) / len(way) if way else 0.0
        return sorted(broken, key=lambda x: RANK[x[1].kind])  # this keeps the order of the markets


class Desk:
    """The trades of one day that follow from the charts in one style."""

    def __init__(self, reader: Reader, style: Style):
        self.reader, self.style = reader, style
        self.begin()

    def begin(self) -> None:
        self.open: dict[str, Trade] = {}
        self.done: list[Trade] = []
        self.stopped = False  # by the kill switch: what is open is closed, and nothing is opened any more
        self._in: list[Trade] = []  # decided, and done at the first price of the next minute
        self._out: list[tuple[str, str]] = []
        self._said: dict[tuple[str, str, int], int] = {}  # when a kind of break last counted

    def add(self, minute: int, bars: dict[str, tuple[float, ...]], broken: list[tuple[str, Break]]) -> None:
        """Decide after the charts have read this minute. What the minute before decided happens at its first price."""
        for m, why in self._out:
            t = self.open.pop(m)
            t.leave, t.exit, t.why = minute, bars[m][0], why
            self.done.append(t)
        for t in self._in:
            t.enter, t.entry = minute, bars[t.market][0]
            t.stop = t.entry * (1 - t.side * WRONG * self.reader.charts[t.market].usual)
            self.open[t.market] = t
        self._in, self._out = [], []
        for m, t in self.open.items():
            if why := self._leaves(t, minute):
                self._out.append((m, why))
        s = self.style
        if not broken or self.stopped or not s.first - 1 <= minute < s.last:
            return
        free = min(PLACES - len(self.open) + len(self._out), s.most - len(self.done) - len(self.open))
        taken = set(self.open)
        for m, b in broken:
            key = m, b.kind, b.side
            if minute - self._said.get(key, -s.again) < s.again:
                continue
            self._said[key] = minute
            if free > 0 and m not in taken and self._wants(m, b):
                self._in.append(Trade(m, b.side, b.kind, minute + 1, 0.0, b.level, 0.0, round(self.reader.lean, 2)))
                taken.add(m)
                free -= 1

    def _wants(self, market: str, b: Break) -> bool:
        s, c = self.style, self.reader.charts[market]
        return market in s.markets and b.side * self.reader.lean >= s.needs and b.side * c.moved >= s.lead and c.rush >= s.rush

    def _leaves(self, t: Trade, minute: int) -> str | None:
        if minute >= END - 1:
            return "end"
        if self.stopped:
            return "stopped"
        if (self.reader.charts[t.market].price - t.stop) * t.side < 0:
            return "wrong"
        return "balance" if self.reader.lean * t.side < self.style.leaves else None


def day(reader: Reader, bars: dict[str, list[tuple[float, ...]]], desks: dict[str, Desk] | None = None) -> dict[str, list[Trade]]:
    """A whole past day: for each market 390 minutes of o, h, l, c, v, vw. Without desks the charts are only read."""
    desks = desks or {}
    reader.begin({m: rows[0][0] for m, rows in bars.items()})
    for d in desks.values():
        d.begin()
    for minute in range(MINUTES):
        now = {m: rows[minute] for m, rows in bars.items()}
        broken = reader.add(minute, now)
        for d in desks.values():
            d.add(minute, now, broken)
    return {k: d.done for k, d in desks.items()}
