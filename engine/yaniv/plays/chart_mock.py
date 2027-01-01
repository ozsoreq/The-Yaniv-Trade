"""The chart reader and the live model in Mock. Each has pretend money of its own, so that they and the model can be compared on the
same days. By day the money works in their trades. At night it works in the night strategy, which buys the same stocks as for
the model (`runner.Purse`).

Every finished minute of all charts is read once, and decided on at once. Before the open it reads the days before. After
a restart it reads today again from the open, which gives the same decisions, and saves only trades that were not saved.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections import deque
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np

from ..clock import Session, is_trading_day, ny_datetime, session
from ..costs import FeeTable
from ..feed.alpaca import AlpacaHistory
from ..store.repo import Repo
from .account import summary
from .chart_bars import WARM, Bars, Rows, days_before, grid
from .chart_replay import CHARTS, LIVE_MODEL, Way, of_trades
from .charts import (
    CLOCKS,
    END,
    EVERY,
    FUNDS,
    LEAD,
    LEAVES,
    MINUTES,
    NEEDS,
    WRONG,
    Desk,
    Reader,
    Trade,
    day,
)
from .live_model import AHEAD, EACH, Before, LiveDesk, Today, expects_enough, name_for
from .minutes import iso
from .runner import MONEY, Loop, Purse, StartedAgain, first_day

EARLY_S = 3600  # before the open it reads the days before
SETTLED_S = 5  # after a minute ends, until its prices are complete
PATIENCE = 5  # minutes that a chart may be late with its first trade
SELLING_S = 1860  # after the open, by which the stocks of the night are sold, or known not to have opened
CATCH_UP_S = 300  # after a start, in which the day and the night wait for each other
OVER = END + 2  # by then everything is closed
OLDER = {"rush": "nightr", "many": "nightm"}  # two styles of an older version. What they still hold is sold, and that is all


def fresh_state() -> dict[str, Any]:
    return {"began": MONEY, "counts": None, "made": 0.0, "since": None, "day": None, "start": MONEY, "before": 0.0, "done": [], "stop": None, "last": None}


class Book:
    """The money of one way of deciding, and its trades."""

    def __init__(self, mock: ChartMock, way: Way):
        self.mock, self.way, self.key = mock, way, f"play:{way.key}"
        self.state: dict[str, Any] = mock.repo.get(self.key) or fresh_state()
        self.desk: Desk | LiveDesk | None = None
        self.took: deque[float] = deque(maxlen=MINUTES)  # milliseconds for each decision
        self.unsaved = False
        self.turn = 0  # rises when the money is set
        self.purse = Purse(mock.repo, way.night, lambda: self.money, f"{way.name}, at night,", self.day_over)

    @property
    def money(self) -> float:
        """All of it, with the profits of the day and the night."""
        return round(self.state["began"] + self.state["made"] + self.purse.state["made"], 2)

    def day_over(self, day: date, now: float) -> bool:
        """Whether the money is free for the night. A day whose charts never came is not waited for."""
        s, end = self.state, session(day)
        if end.is_early_close or (s["last"] or "") >= day.isoformat():
            return True
        return s["day"] != day.isoformat() and now >= end.close_ts + SELLING_S and not self.mock.just_started

    def unfinished(self) -> str | None:
        """The day that was begun and not ended."""
        s = self.state
        return s["day"] if s["day"] and s["last"] != s["day"] else None

    def of(self, today: date) -> dict[str, Any]:
        """The state to go on from, which is a new one on a new day."""
        s = dict(self.state)
        if s["day"] != today.isoformat():
            s |= {"day": today.isoformat(), "done": [], "stop": None, "start": round(self.money - (self.purse.late or self.purse.held), 2), "before": s["made"], "since": s["since"] or today.isoformat()}
        return s

    def _trades(self, today: date, state: dict[str, Any]) -> list[tuple[Trade, dict[str, Any]]]:
        """What it bought today, in that order. What is not sold yet counts with the last price."""
        assert self.desk
        m = self.mock
        bought = sorted([*self.desk.done, *self.desk.open.values()], key=lambda t: t.enter)
        rows = [t.row() if t.leave is not None else [t.market, t.enter, MINUTES, t.entry, m.reader.charts[t.market].price, "end", t.lean] for t in bought]
        return [(t, x) for t, x in zip(bought, of_trades(today, rows, state["start"], m.fees, self.way), strict=True) if x]

    async def save(self, today: date, state: dict[str, Any]) -> None:
        """Save what was closed, and after the last trade the day."""
        if state["last"] == today.isoformat():  # it was over already, and is only read again after a restart
            return
        trades = [x for t, x in self._trades(today, state) if t.leave is not None]
        new = [t for t in trades if t["id"] not in state["done"]]
        over = self.mock.seen >= OVER
        state["done"] = [t["id"] for t in trades]
        state["made"] = round(state["before"] + sum(t["net"] for t in trades), 2)
        batch: list[tuple[str, dict[str, Any]]] = [("trade", t) for t in new]
        line = summary(today, state["start"], trades)
        if over:
            state["last"] = today.isoformat()
            batch.append(("day", dict(line)))
        turn = self.turn
        if new or over or state != self.state:
            await asyncio.to_thread(self.mock.repo.save_batch, self.way.key, [*batch, ("state", {"key": self.key, "value": state})])
        if turn != self.turn:
            self.mock.repo.set(self.key, self.state)
            return
        self.state = state
        for t in new:
            self.mock.tell(self.way.key, f"{self.way.name} sold {t['qty']} {t['symbol']}: {t['net']:+,.2f} dollars after costs. {t['exit_text']}.", False)
        if over:
            self.mock.tell(self.way.key, f"{self.way.name} is done for today: {line['net']:+,.2f} dollars after costs in {len(trades)} trades." if trades else f"{self.way.name} made no trade today. {self.way.quiet}.", True)

    def open(self) -> list[dict[str, Any]]:
        m, today = self.mock, self.mock.today
        if not self.desk or not today or not m.rows or self.state["last"] == today.isoformat():
            return []
        return [{k: x[k] for k in ("symbol", "side", "qty", "entry_ts", "entry_price", "reason")} | {"price": x["exit_price"], "pnl": x["net"], "stop": t.stop or None, "says": t.lean}
                for t, x in self._trades(today, self.of(today)) if t.leave is None]

    def made_today(self) -> float:
        d = ny_datetime(self.mock.now()).date().isoformat()
        return round(self.purse.made_on(d) + (self.state["made"] - self.state["before"] + sum(x["pnl"] for x in self.open()) if self.state["day"] == d else 0.0), 2)

    def set_money(self, money: float) -> None:
        """Start again with other pretend money, from the next whole day on."""
        now = self.mock.now()
        today = ny_datetime(now).date().isoformat()
        begun, first = first_day(now)
        self.state = {**fresh_state(), "began": money, "start": money, "counts": first.isoformat(), "last": today if begun else self.state["last"], "day": today if begun else None}
        self.turn += 1
        self.mock.repo.set(self.key, self.state)
        self.purse.reset()


class ChartMock(Loop):
    def __init__(self, repo: Repo, folder: Path, alpaca: AlpacaHistory | None, now: Callable[[], float], tell: Callable[[str, str, bool], None], killed: Callable[[], bool] = lambda: False):
        self.repo, self.folder, self.alpaca, self.now, self.tell, self.killed = repo, folder, alpaca, now, tell, killed
        self.bars = Bars(folder / "bars", alpaca)
        self.on = lambda: True
        self._began_at = time.monotonic()
        self.book, self.live = Book(self, CHARTS), Book(self, LIVE_MODEL)
        self.books = {b.way.key: b for b in (self.book, self.live)}
        self.expects: Today | None = None  # what the live model knows of today
        self.older = {k: p for k, mode in OLDER.items() if (p := Purse(repo, mode, lambda k=k: self._left(k), f"The older chart style “{k}”")).state["holding"]}
        for p in self.older.values():
            p.ends = True
        self.reader = Reader(())  # with all days before `today` read
        self.today: date | None = None
        self.rows: dict[str, Rows] = {}  # the minutes of today
        self.line: dict[str, list[float]] = {}  # the balance point after each of them
        self.seen = 0  # minutes that were decided on
        self.asked_ms: float | None = None  # how long Alpaca took to answer the last time
        self.fees = FeeTable(repo.fees())

    @property
    def just_started(self) -> bool:
        return time.monotonic() - self._began_at < CATCH_UP_S

    def _left(self, style: str) -> float:
        """The money of an older style."""
        day, night = self.repo.get(f"play:{style}") or fresh_state(), self.repo.get(f"play:{OLDER[style]}") or {"made": 0.0}
        return round(day["began"] + day["made"] + night["made"], 2)

    async def step(self) -> None:
        now = self.now()
        today = ny_datetime(now).date()
        if old := min((d for b in self.books.values() if (d := b.unfinished()) and d != today.isoformat()), default=None):
            today = date.fromisoformat(old)  # the engine was off when that day ended, so it is ended first
        if not is_trading_day(today) or (at := session(today)).is_early_close or now < at.open_ts - EARLY_S:
            return
        await self._ready(today)
        if any(b.purse.unsold(today) for b in self.books.values()) and (now < at.open_ts + SELLING_S or self.just_started):
            return  # first the night strategy sells, because its money is that of the day
        if now >= at.open_ts + 60 + SETTLED_S:
            with contextlib.suppress(StartedAgain):
                await self._go_on(today, at, now)

    async def _ready(self, today: date) -> None:
        """Read the days before today."""
        if self.today == today:
            return
        self.today = None
        past = await self.bars.of_days(days_before(today, WARM))
        if len(past) < WARM or any(len(charts) < len(self.bars.markets) / 2 for charts in past.values()):
            raise ConnectionError("too few past days")

        def read() -> tuple[Reader, Today]:
            reader, before = Reader(self.bars.markets), Before(self.bars.markets)
            for charts in past.values():
                day(reader, charts)
                before.add(np.array([charts.get(m, [(np.nan,) * 6] * MINUTES) for m in self.bars.markets]))
            return reader, Today(self.folder / "models", today, before)

        self.reader, self.expects = await asyncio.to_thread(read)
        self.book.desk, self.live.desk = Desk(self.reader), LiveDesk(self.expects.says)
        for b in self.books.values():
            b.unsaved = False
            b.took.clear()
        self.rows, self.line, self.seen, self.today = {}, {}, 0, today

    async def _go_on(self, today: date, at: Session, now: float) -> None:
        """Every minute that ended since the last look."""
        assert self.alpaca
        until = min(MINUTES, int(now - SETTLED_S - at.open_ts) // 60)
        books = list(self.books.values())
        states, turns = [b.of(today) for b in books], [b.turn for b in books]
        if until > self.seen:
            t0 = time.perf_counter()
            got = await self.alpaca.bars(self.bars.markets, "1Min", iso(at.open_ts + self.seen * 60), iso(at.open_ts + until * 60 - 1))
            self.asked_ms = (time.perf_counter() - t0) * 1000
            if turns != [b.turn for b in books]:
                raise StartedAgain
            new = {m: grid(got[m], at.open_ts, self.seen, until, self.rows[m][-1][3] if self.rows else None) for m in self.rows or self.bars.markets}
            if not self.rows:
                new = {m: x for m, x in new.items() if x}
                if not new or (len(new) < len(self.bars.markets) and until <= PATIENCE):
                    return
                self.reader.begin({m: x[0][0] for m, x in new.items()})
            for b, state in zip(books, states, strict=True):
                if self.killed() and self.seen < OVER and state["stop"] is None:
                    state["stop"] = until - 1  # what is held is sold at the next price
                b.unsaved = True
            for i in range(until - self.seen):
                self._decide({m: x[i] for m, x in new.items()}, [s["stop"] for s in states])
        for b, state in zip(books, states, strict=True):
            if b.unsaved:
                self.fees = FeeTable(self.repo.fees())
                await b.save(today, state)
                b.unsaved = False

    def _decide(self, bars: dict[str, tuple[float, ...]], stops: list[int | None]) -> None:
        """One finished minute. This is all that happens between the price and the decisions."""
        charts, live = self.book.desk, self.live.desk
        assert isinstance(charts, Desk) and isinstance(live, LiveDesk) and self.expects
        charts.stopped, live.stopped = (stop is not None and self.seen >= stop for stop in stops)
        t0 = time.perf_counter()
        self.reader.add(bars)
        charts.add(self.seen, bars)
        t1 = time.perf_counter()
        looked = live.look
        self.expects.add(self.seen, bars)
        live.add(self.seen, {m: r[0] for m, r in bars.items()})
        self.book.took.append((t1 - t0) * 1000)
        if live.look is not looked:  # in the minutes between there is nothing to decide
            self.live.took.append((time.perf_counter() - t1) * 1000)
        for m, r in bars.items():
            self.rows.setdefault(m, []).append(r)
            self.line.setdefault(m, []).append(self.reader.charts[m].balance)
        self.seen += 1

    # -- for the screen ------------------------------------------------------------------------------------------------

    def _view(self, b: Book) -> dict[str, Any]:
        """What both ways have in common."""
        live, took = self.today if self.today and self.rows else None, list(b.took)
        return {"on": self.alpaca is not None and self.on(), "error": self.error, "money": b.money, "began": b.state["began"], "since": min((x for x in (b.state["since"], b.purse.state["since"]) if x), default=None), "night": b.purse.view(), "overnight": b.purse.held,
                "today": live and live.isoformat(), "over": b.state["last"] is not None and b.state["last"] == b.state["day"], "minutes": self.seen, "places": b.way.places, "every": EVERY, "clocks": len(CLOCKS),
                "finished": len(b.state["done"]) if live and b.state["day"] == live.isoformat() else 0, "open": b.open(), "markets": list(self.bars.markets),
                "speed": {"usual_ms": round(float(np.median(took)), 3), "slowest_ms": round(max(took), 3), "decisions": len(took), "asked_ms": self.asked_ms and round(self.asked_ms)} if took else None}

    def _chart(self, m: str) -> dict[str, Any]:
        c = self.reader.charts[m]
        return {"market": m, "price": c.price, "usual_pct": round(c.usual * 100, 2), "change_pct": round((c.price / c.close - 1) * 100, 2) if c.close and not c.split else None}

    def view(self) -> dict[str, Any]:
        live, charts = bool(self.today and self.rows), []
        for m in self.rows if live else ():
            c = self.reader.charts[m]
            charts.append({**self._chart(m), "balance": c.balance, "points": c.points, "moved": round(c.moved, 2)})
        return {**self._view(self.book), "lean": round(self.reader.lean, 3) if live else None, "needs": NEEDS, "leaves": LEAVES, "lead": LEAD, "wrong": WRONG, "trades": list(FUNDS), "charts": charts}

    def view_live(self) -> dict[str, Any]:
        """The live model: what it expects of each market."""
        look = self.live.desk.look if isinstance(self.live.desk, LiveDesk) and self.today and self.rows else None
        name = self.expects.name if self.expects else name_for(self.folder / "models", f"{ny_datetime(self.now()):%Y-%m}")
        rows = [{**self._chart(m), "expects_pct": round(e * 100, 3), "needs_pct": round(expects_enough(m) * 100, 3)} for m, e in look.expects.items()] if look else []
        return {**self._view(self.live), "learned_before": name, "looked": look and session(self.today).open_ts + (look.minute + 1) * 60 if self.today else None, "ahead": AHEAD, "each": EACH,
                "expects": sorted(rows, key=lambda r: -r["expects_pct"])}

    def chart(self, market: str, way: str = CHARTS.key) -> dict[str, Any] | None:
        """One chart of today with what was read from it, and the trades of one way of deciding."""
        desk = self.books[way].desk
        if not desk or not self.today or market not in self.rows:
            return None
        rows, c = self.rows[market], self.reader.charts[market]
        t0 = session(self.today).open_ts

        def at(minute: int) -> int:
            return t0 + minute * 60

        trades = [{"side": 1, "enter": at(t.enter), "entry": t.entry, "leave": None if t.leave is None else at(t.leave), "exit": t.exit, "stop": t.stop or None, "why": self.books[way].way.reason}
                  for t in [*desk.done, *desk.open.values()] if t.market == market]
        return {"market": market, "day": self.today.isoformat(), "open_ts": t0, "price": [r[3] for r in rows], "high": [r[1] for r in rows], "low": [r[2] for r in rows], "balance": [round(b, 4) for b in self.line[market]],
                "yesterday": c.close if not c.split else None, "open": c.open, "enough": c.close * (1 + LEAD * c.usual) if way == CHARTS.key and c.ready and c.close and not c.split and market in FUNDS else None, "trades": trades}
