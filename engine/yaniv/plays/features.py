"""What is known about every stock on the evening of a day, from daily prices only.

Everything is measured shortly before the close: `price` is the price at that moment, highs, lows and volumes are used
up to the day before. When it learns from the past, the closing price takes the place of `price`. What counts is how a
stock compares with the other stocks of that evening, so each number becomes a rank from 0 to 254. 255 means unknown.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass

import numpy as np

MOST_TRADED = 1000
TRADED_DAYS = 20
LEAST_PRICE = 5.0
WRONG = 0.6  # a stock that moves this much in one night or day is more often an error than a chance
LEARN_FROM = 60  # the first days know too little about every stock
TAIL = 330  # days that are needed to know everything about the last one
UNKNOWN = 255
SPANS = (1, 2, 5, 10, 20, 60, 120, 250)
_COLS = 384  # stocks at once, so that the work fits in the memory of a small server


@dataclass
class Panel:
    """Prices as days × stocks. o, h, l, c are free of splits and dividends, raw_c and v are as traded."""

    days: np.ndarray
    names: np.ndarray
    o: np.ndarray
    h: np.ndarray
    l: np.ndarray  # noqa: E741
    c: np.ndarray
    raw_c: np.ndarray
    v: np.ndarray

    def tail(self, n: int) -> Panel:
        return Panel(self.days[-n:], self.names, *(x[-n:] for x in (self.o, self.h, self.l, self.c, self.raw_c, self.v)))

    def view(self, a: int, b: int) -> Panel:
        return Panel(self.days, self.names[a:b], *(x[:, a:b] for x in (self.o, self.h, self.l, self.c, self.raw_c, self.v)))

    def only(self, stocks: np.ndarray) -> Panel:
        return Panel(self.days, self.names[stocks], *(x[:, stocks] for x in (self.o, self.h, self.l, self.c, self.raw_c, self.v)))


# -- rolling numbers. Each looks at the last `n` days including the current one ---------------------------------------


def _by_columns(fn: Callable[..., np.ndarray], *xs: np.ndarray) -> np.ndarray:
    out = np.empty(xs[0].shape, np.float32)
    for a in range(0, out.shape[1], _COLS):
        out[:, a:a + _COLS] = fn(*(x[:, a:a + _COLS] for x in xs))
    return out


def lag(x: np.ndarray, n: int) -> np.ndarray:
    if n == 0:
        return x
    out = np.full(x.shape, np.nan, np.float32)
    out[n:] = x[:-n]
    return out


def _window(x: np.ndarray, n: int) -> np.ndarray:
    total = np.cumsum(x, axis=0, dtype=np.float64)
    total[n:] = total[n:] - total[:-n].copy()
    return total


def rolling_sum(x: np.ndarray, n: int, least: int) -> np.ndarray:
    def fn(x: np.ndarray) -> np.ndarray:
        ok = np.isfinite(x)
        return np.where(_window(ok, n) >= least, _window(np.where(ok, x, 0), n), np.nan)
    return _by_columns(fn, x)


def rolling_mean(x: np.ndarray, n: int, least: int) -> np.ndarray:
    def fn(x: np.ndarray) -> np.ndarray:
        ok = np.isfinite(x)
        k = _window(ok, n)
        return np.where(k >= least, _window(np.where(ok, x, 0), n) / np.maximum(k, 1), np.nan)
    return _by_columns(fn, x)


def rolling_std(x: np.ndarray, n: int, least: int) -> np.ndarray:
    def fn(x: np.ndarray) -> np.ndarray:
        ok = np.isfinite(x)
        y = np.where(ok, x, 0).astype(np.float64)
        k = _window(ok, n)
        mean = _window(y, n) / np.maximum(k, 1)
        var = (_window(y * y, n) - k * mean * mean) / np.maximum(k - 1, 1)
        return np.where((k >= least) & (k > 1), np.sqrt(np.maximum(var, 0)), np.nan)
    return _by_columns(fn, x)


def rolling_max(x: np.ndarray, n: int, least: int) -> np.ndarray:
    """The largest of each window: the best of the end of one block and the start of the next."""
    def fn(x: np.ndarray) -> np.ndarray:
        ok = np.isfinite(x)
        rows = len(x)
        y = np.full((-(-rows // n) * n, x.shape[1]), -np.inf, np.float32)
        y[:rows] = np.where(ok, x, -np.inf)
        blocks = y.reshape(-1, n, x.shape[1])
        start = np.maximum.accumulate(blocks, axis=1).reshape(y.shape)
        end = np.maximum.accumulate(blocks[:, ::-1], axis=1)[:, ::-1].reshape(y.shape)
        best = start[:rows].copy()
        best[n - 1:] = np.maximum(best[n - 1:], end[:rows - n + 1])
        return np.where(_window(ok, n) >= least, best, np.nan)
    return _by_columns(fn, x)


# -- features ----------------------------------------------------------------------------------------------------------


def traded(p: Panel) -> np.ndarray:
    """How many dollars of each stock are usually traded in a day, as known the day before."""
    return lag(rolling_mean(p.raw_c * p.v, TRADED_DAYS, 15), 1)


def eligible(p: Panel, most: int = MOST_TRADED) -> np.ndarray:
    """The most traded stocks of each evening, judged by what was known the day before."""
    usd, before = traded(p), lag(p.raw_c, 1)
    usd = np.where((before > LEAST_PRICE) & np.isfinite(p.c), usd, np.nan)
    out = np.zeros(usd.shape, bool)
    for t in range(len(usd)):
        known = np.flatnonzero(np.isfinite(usd[t]))
        best = known[np.argsort(-usd[t, known], kind="stable")[:most]]
        out[t, best] = True
    return out


def _measure(p: Panel, price: np.ndarray) -> Iterator[tuple[str, np.ndarray]]:
    with np.errstate(all="ignore"):
        night = np.log(p.o / lag(p.c, 1))
        day = np.log(p.c / p.o)
        whole = night + day
        so_far = day if price is p.c or np.shares_memory(price, p.c) else np.log(price / p.o)
        for n in SPANS:
            least = max(1, int((n - 1) * 0.8))
            a = night if n == 1 else rolling_sum(lag(night, 1), n - 1, least) + night
            b = so_far if n == 1 else rolling_sum(lag(day, 1), n - 1, least) + so_far
            yield f"night{n}", a
            yield f"day{n}", b
            yield f"all{n}", a + b
        yield "year", rolling_sum(lag(whole, 21), 230, 180)
        for n in (10, 60):
            yield f"swing{n}", rolling_std(lag(whole, 1), n, 8)
            yield f"night_swing{n}", rolling_std(night, n, 8) / rolling_std(lag(day, 1), n, 8)
        usd = p.raw_c * p.v
        usual = lag(rolling_mean(usd, TRADED_DAYS, 15), 1)
        yield "traded", usual
        yield "busy1", lag(usd, 1) / usual
        yield "busy5", rolling_mean(lag(usd, 1), 5, 5) / rolling_mean(lag(usd, 1), 60, 40)
        for n in (20, 250):
            yield f"high{n}", price / rolling_max(lag(p.h, 1), n, int(n * 0.75))
            yield f"low{n}", price / -rolling_max(-lag(p.l, 1), n, int(n * 0.75))
        yield "best_day", rolling_max(lag(whole, 1), 20, 15)
        for n in (60, 250):
            yield f"steady{n}", rolling_mean(night, n, int(n * 0.8)) / rolling_std(night, n, int(n * 0.8))
        yield "weekday", lag(night, 4) + lag(night, 9) + lag(night, 14) + lag(night, 19)
        # The last day with far more trading than usual, often news: how long ago it was, and how the stock moved
        news = np.zeros(price.shape, bool)
        news[1:] = (usd / usual > 2.5)[:-1]
        moved = lag(whole, 1)
        since = np.full(price.shape[1], 60, np.float32)
        react = np.full(price.shape[1], np.nan, np.float32)
        ages, moves = np.empty(price.shape, np.float32), np.empty(price.shape, np.float32)
        for t in range(len(price)):
            since = np.where(news[t], 1, np.minimum(since + 1, 60))
            react = np.where(news[t], moved[t], np.where(since >= 60, np.nan, react))
            ages[t], moves[t] = -since, react
        yield "news_age", ages
        yield "news_move", moves


NAMES = (*(f"{k}{n}" for n in SPANS for k in ("night", "day", "all")), "year", "swing10", "night_swing10", "swing60", "night_swing60", "traded", "busy1", "busy5",
         "high20", "low20", "high250", "low250", "best_day", "steady60", "steady250", "weekday", "news_age", "news_move")


@dataclass
class Rows:
    """Every eligible stock of every evening, one row each, sorted by day."""

    x: np.ndarray  # rows × features, as ranks
    day: np.ndarray
    stock: np.ndarray
    start: np.ndarray  # the first row of each day, and one more at the end

    def of(self, first: int, last: int) -> slice:
        """The rows of the days from `first` up to, not including, `last`."""
        return slice(int(self.start[first]), int(self.start[last]))


def ranks(x: np.ndarray, start: np.ndarray) -> np.ndarray:
    """0 for the smallest of its day, 254 for the largest."""
    out = np.full(len(x), UNKNOWN, np.uint8)
    for a, b in zip(start[:-1], start[1:], strict=True):
        v = x[a:b]
        known = np.flatnonzero(np.isfinite(v))
        if len(known) < 2:
            continue
        order = np.argsort(v[known], kind="stable")
        place = np.empty(len(known), np.float32)
        place[order] = np.arange(len(known))
        out[a + known] = np.round(place / (len(known) - 1) * 254)
    return out


def build(p: Panel, price: np.ndarray | None = None, first: int = 0, tell: Callable[[int, int], None] | None = None) -> Rows:
    """Rows for every day from `first` on."""
    price = p.c if price is None else price
    ok = eligible(Panel(p.days, p.names, p.o, p.h, p.l, price, p.raw_c, p.v)) & np.isfinite(price) & np.isfinite(p.o)
    ok[:first] = False
    day, stock = np.nonzero(ok)
    start = np.searchsorted(day, np.arange(len(p.days) + 1))
    x = np.empty((len(day), len(NAMES)), np.uint8, order="F")
    # A few hundred stocks at a time, side by side, so that only one number of all stocks is in memory at once
    blocks = [np.arange(a, min(a + _COLS, len(p.names))) for a in range(0, len(p.names), _COLS)]
    where = [np.flatnonzero((stock >= b[0]) & (stock <= b[-1])) for b in blocks]
    parts = [_measure(p.view(b[0], b[-1] + 1), price[:, b[0]:b[-1] + 1]) for b in blocks]
    values = np.empty(len(day), np.float32)
    for i, name in enumerate(NAMES):
        for b, w, part in zip(blocks, where, parts, strict=True):
            got, block = next(part)
            assert got == name
            values[w] = block[day[w], stock[w] - b[0]]
        x[:, i] = ranks(values, start)
        if tell:
            tell(i + 1, len(NAMES))
    return Rows(x, day.astype(np.int32), stock.astype(np.int32), start)
