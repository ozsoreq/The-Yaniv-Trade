"""Real prices about a quarter of an hour late, from Alpaca's free plan, for Mock without a broker.

Alpaca gives away the trades and quotes of all exchanges once they are 15 minutes old. The engine then runs on a
clock that is DELAY_S behind. Every pretend order still meets the prices that really followed it. Never used for
real money: LiveEngine only takes this feed when no broker is connected.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable

from ..clock import ny_datetime
from ..market.bars import BarBuilder
from ..model import Sec
from ..universe import ALL_SYMBOLS
from .alpaca import NOT_CURRENT, QUOTE_STEP_S, SHARES_SINCE, AlpacaHistory, parse_ts

log = logging.getLogger(__name__)

DELAY_S = 17 * 60
OLD_ENOUGH_S = 15 * 60 + 20  # Alpaca refuses anything younger than 15 minutes; the rest is for clocks that differ
WINDOW_S = 120  # ask for at most this much at once
STEP_S = 10  # and for at least this much, to stay far from the limit of 200 requests a minute
AHEAD_S = 1800  # while catching up, keep at most this much in memory
RETRY_S = 20


class DelayedFeed:
    lag_s = 0.0
    delayed = False  # late on purpose, so the bars are used

    def __init__(self, alpaca: AlpacaHistory, now: Callable[[], float] = time.time, symbols: tuple[str, ...] = ALL_SYMBOLS):
        self.alpaca, self.now, self.symbols = alpaca, now, symbols
        self.builders = {s: BarBuilder() for s in symbols}
        self.connected = False
        self.error: str | None = None
        self._bars: dict[int, dict[str, Sec]] = {}
        self._first = 0  # the first second that is wanted
        self._next = 0  # the first second that is not here yet
        self._taken = 0

    def start(self, second: int) -> None:
        """Deliver every second from this one on. The minute before gives the quote that stands at its start."""
        self.builders = {s: BarBuilder() for s in self.symbols}
        self._bars.clear()
        self._first, self._taken, self._next = second, second, second - 60

    def ready(self, second: int) -> bool:
        return second < self._next

    def quote(self, symbol: str) -> tuple[float, float]:
        b = self.builders[symbol]
        return b.bid, b.ask

    def take(self, second: int) -> dict[str, Sec]:
        self._taken = second
        return self._bars.pop(second, {})

    async def run(self) -> None:
        while True:
            end = min(self._next + WINDOW_S, int(self.now() - OLD_ENOUGH_S), self._taken + AHEAD_S)
            if not self._first or end - self._next < STEP_S:
                await asyncio.sleep(1)
                continue
            try:
                await self._fetch(self._next, end)
                self.connected, self.error = True, None
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.connected = False
                self.error = ("Alpaca did not accept the request for prices. Check the Alpaca keys in the engine's secrets."
                              if isinstance(e, PermissionError) else "Alpaca does not answer. The engine keeps trying.")
                log.warning("delayed prices: %s: %s", type(e).__name__, e)
                await asyncio.sleep(RETRY_S)

    async def _fetch(self, start: int, end: int) -> None:
        first = self._first
        quotes, trades = await asyncio.gather(self.alpaca.window("quotes", self.symbols, start, end), self.alpaca.window("trades", self.symbols, start, end))
        if (first, start) != (self._first, self._next):
            return  # started again somewhere else in the meantime
        for n, s in enumerate(self.symbols):
            self._build(s, quotes.get(s, []), trades.get(s, []), start, end)
            if n % 4 == 3:
                await asyncio.sleep(0)
        self._next = end

    def _build(self, symbol: str, quotes: list[dict], trades: list[dict], start: int, end: int) -> None:
        """The same steps as AlpacaHistory.build_day, so that a mock day and a later replay of it see the same bars."""
        lot = 1 if ny_datetime(start).date() >= SHARES_SINCE else 100
        base: dict[str, int] = {}
        kept: dict[int, tuple[float, int, dict]] = {}  # the last quote of each tenth of a second
        for r in quotes:
            t = parse_ts(r["t"], base)
            kept[int(t / QUOTE_STEP_S)] = (t, 0, r)
        events = [*kept.values(), *((t, 1, r) for r in trades if (t := parse_ts(r["t"], base)) >= self._first and not NOT_CURRENT.intersection(r.get("c") or ()))]
        events.sort(key=lambda e: e[:2])
        b, i = self.builders[symbol], 0
        for sec in range(start, end):
            while i < len(events) and events[i][0] < sec + 1:
                t, trade, r = events[i]
                if trade:
                    b.trade(t, r["p"], r["s"])
                else:
                    b.quote(t, r["bp"], r["ap"], r["bs"] * lot, r["as"] * lot)
                i += 1
            if sec >= self._first and (bar := b.close_second(sec)) is not None:
                self._bars.setdefault(sec, {})[symbol] = bar

    async def close(self) -> None:
        await self.alpaca.http.aclose()

