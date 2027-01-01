"""The chart reader in Mock. Each of its styles has pretend money of its own, so that they and the model can be compared
on the same days. By day the money works in the trades of the charts. At night it works in the night strategy, which buys
the same stocks as for the model (`runner.Purse`).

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
from .chart_replay import of_trade
from .charts import END, KINDS, MINUTES, PLACES, STYLES, Desk, Reader, day
from .minutes import iso
from .runner import MONEY, Loop, Purse, StartedAgain, first_day

EARLY_S = 3600  # before the open it reads the days before
SETTLED_S = 5  # after a minute ends, until its prices are complete
PATIENCE = 5  # minutes that a chart may be late with its first trade
SELLING_S = 1860  # after the open, by which the stocks of the night are sold, or known not to have opened
CATCH_UP_S = 300  # after a start, in which the day and the night wait for each other
OVER = END + 2  # by then everything is closed
NAMES = {"charts": "The chart reader", "rush": "The chart reader of strong breaks", "many": "The chart reader with many trades"}
NIGHTS = {"charts": "nightc", "rush": "nightr", "many": "nightm"}  # under what the nights of each are saved


def fresh_state() -> dict[str, Any]:
    return {"began": MONEY, "counts": None, "made": 0.0, "since": None, "day": None, "start": MONEY, "before": 0.0, "done": [], "stop": None, "last": None}


class Book:
    """The money and the trades of one style."""

    def __init__(self, mock: ChartMock, style: str):
        self.mock, self.style, self.key = mock, style, f"play:{style}"
        self.state: dict[str, Any] = mock.repo.get(self.key) or fresh_state()
        self.desk: Desk | None = None
        self.unsaved = False
        self.turn = 0  # rises when the money is set
        self.purse = Purse(mock.repo, NIGHTS[style], lambda: self.money, f"{NAMES[style]}, at night,", self.day_over)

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

    async def save(self, today: date, state: dict[str, Any]) -> None:
        """Save what was closed, and after the last trade the day."""
        if state["last"] == today.isoformat():  # it was over already, and is only read again after a restart
            return
        assert self.desk
        trades = [x for t in self.desk.done
                  if (x := of_trade(self.style, today, t.market, t.side, t.kind, t.enter, t.leave or 0, t.entry, t.exit or 0.0, t.why, t.lean, state["start"], self.mock.fees))]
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
            await asyncio.to_thread(self.mock.repo.save_batch, self.style, [*batch, ("state", {"key": self.key, "value": state})])
        if turn != self.turn:
            self.mock.repo.set(self.key, self.state)
            return
        self.state = state
        name = NAMES[self.style]
        for t in new:
            self.mock.tell(self.style, f"{name} {'sold' if t['side'] == 'long' else 'bought back'} {t['qty']} {t['symbol']}: {t['net']:+,.2f} dollars after costs. {t['exit_text']}.", False)
        if over:
            self.mock.tell(self.style, f"{name} is done for today: {line['net']:+,.2f} dollars after costs in {len(trades)} trades." if trades else f"{name} made no trade today. No break was good enough.", self.style == "charts")

    def open(self) -> list[dict[str, Any]]:
        m, today = self.mock, self.mock.today
        if not self.desk or not today or not m.rows or self.state["last"] == today.isoformat():
            return []
        out = []
        for t in self.desk.open.values():
            price = m.reader.charts[t.market].price
            if x := of_trade(self.style, today, t.market, t.side, t.kind, t.enter, m.seen, t.entry, price, "end", t.lean, self.state["start"], m.fees):
                out.append({k: x[k] for k in ("symbol", "side", "qty", "entry_ts", "entry_price", "reason")} | {"price": price, "pnl": x["net"], "stop": t.stop, "level": t.level})
        return out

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
        self.repo, self.alpaca, self.now, self.tell, self.killed = repo, alpaca, now, tell, killed
        self.bars = Bars(folder / "bars", alpaca)
        self.on = lambda: True
        self._began_at = time.monotonic()
        self.books = {k: Book(self, k) for k in STYLES}
        self.reader = Reader(())  # with all days before `today` read
        self.today: date | None = None
        self.rows: dict[str, Rows] = {}  # the minutes of today
        self.line: dict[str, list[float]] = {}  # the balance point after each of them
        self.seen = 0  # minutes that were decided on
        self.took: deque[float] = deque(maxlen=MINUTES)  # milliseconds for each decision
        self.asked_ms: float | None = None  # how long Alpaca took to answer the last time
        self.fees = FeeTable(repo.fees())

    @property
    def just_started(self) -> bool:
        return time.monotonic() - self._began_at < CATCH_UP_S

    async def step(self) -> None:
        now = self.now()
        today = ny_datetime(now).date()
        if old := [d for b in self.books.values() if (d := b.unfinished()) and d != today.isoformat()]:
            today = date.fromisoformat(min(old))  # the engine was off when that day ended, so it is ended first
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

        def read() -> Reader:
            reader = Reader(self.bars.markets)
            for charts in past.values():
                day(reader, charts)
            return reader

        self.reader = await asyncio.to_thread(read)
        for k, b in self.books.items():
            b.desk, b.unsaved = Desk(self.reader, STYLES[k]), False
        self.took.clear()
        self.rows, self.line, self.seen, self.today = {}, {}, 0, today

    async def _go_on(self, today: date, at: Session, now: float) -> None:
        """Every minute that ended since the last look."""
        assert self.alpaca
        until = min(MINUTES, int(now - SETTLED_S - at.open_ts) // 60)
        books = self.books.values()
        states, turns = {b.style: b.of(today) for b in books}, {b.style: b.turn for b in books}
        if until > self.seen:
            t0 = time.perf_counter()
            got = await self.alpaca.bars(self.bars.markets, "1Min", iso(at.open_ts + self.seen * 60), iso(at.open_ts + until * 60 - 1))
            self.asked_ms = (time.perf_counter() - t0) * 1000
            if any(b.turn != turns[b.style] for b in books):
                raise StartedAgain
            new = {m: grid(got[m], at.open_ts, self.seen, until, self.rows[m][-1][3] if self.rows else None) for m in self.rows or self.bars.markets}
            if not self.rows:
                new = {m: x for m, x in new.items() if x}
                if not new or (len(new) < len(self.bars.markets) and until <= PATIENCE):
                    return
                self.reader.begin({m: x[0][0] for m, x in new.items()})
            if self.killed() and self.seen < OVER:
                for s in states.values():
                    if s["stop"] is None:
                        s["stop"] = until - 1  # what is held is closed at the next price
            for b in books:
                b.unsaved = True
            for i in range(until - self.seen):
                self._decide({m: x[i] for m, x in new.items()}, {k: s["stop"] for k, s in states.items()})
        if any(b.unsaved for b in books):
            self.fees = FeeTable(self.repo.fees())
            for b in books:
                if b.unsaved and b.turn == turns[b.style]:  # unless its money was set while another one was saved
                    await b.save(today, states[b.style])
                b.unsaved = False

    def _decide(self, bars: dict[str, tuple[float, ...]], stops: dict[str, int | None]) -> None:
        """One finished minute. This is all that happens between the price and the decision."""
        t0 = time.perf_counter()
        broken = self.reader.add(self.seen, bars)
        for k, b in self.books.items():
            assert b.desk
            if (stop := stops[k]) is not None and self.seen >= stop:
                b.desk.stopped = True
            b.desk.add(self.seen, bars, broken)
        self.took.append((time.perf_counter() - t0) * 1000)
        for m, r in bars.items():
            self.rows.setdefault(m, []).append(r)
            self.line.setdefault(m, []).append(self.reader.charts[m].balance)
        self.seen += 1

    def set_money(self, style: str, money: float) -> None:
        self.books[style].set_money(money)

    # -- for the screen ------------------------------------------------------------------------------------------------

    def view(self, style: str) -> dict[str, Any]:
        b, rules = self.books[style], STYLES[style]
        live = self.today if self.today and self.rows else None
        charts = []
        for m in self.rows if live else ():
            c = self.reader.charts[m]
            x = c.seen()
            charts.append({"market": m, **{k: x[k] for k in ("price", "balance", "points", "above", "below")}, "change_pct": round((c.price / c.close - 1) * 100, 2) if c.close and not c.split else None})
        took = list(self.took)
        return {"on": self.alpaca is not None and self.on(), "error": self.error, "style": style, "money": b.money, "began": b.state["began"], "since": min((x for x in (b.state["since"], b.purse.state["since"]) if x), default=None), "night": b.purse.view(), "overnight": b.purse.held, "today": live and live.isoformat(),
                "over": b.state["last"] is not None and b.state["last"] == b.state["day"], "minutes": self.seen, "lean": round(self.reader.lean, 3) if live else None, "places": PLACES,
                "needs": rules.needs, "leaves": rules.leaves, "lead": rules.lead, "rush": rules.rush, "trades": list(rules.markets), "first": rules.first, "most": rules.most, "finished": len(b.state["done"]) if live and b.state["day"] == live.isoformat() else 0,
                "open": b.open(), "charts": charts, "markets": list(self.bars.markets),
                "speed": {"usual_ms": round(float(np.median(took)), 3), "slowest_ms": round(max(took), 3), "decisions": len(took), "asked_ms": self.asked_ms and round(self.asked_ms)} if took else None}

    def chart(self, market: str, style: str) -> dict[str, Any] | None:
        """One chart of today with everything that was read from it."""
        desk = self.books[style].desk
        if not desk or not self.today or market not in self.rows:
            return None
        rows, c = self.rows[market], self.reader.charts[market]
        t0 = session(self.today).open_ts

        def at(minute: int) -> int:
            return t0 + minute * 60

        trades = [{"side": t.side, "enter": at(t.enter), "entry": t.entry, "leave": None if t.leave is None else at(t.leave), "exit": t.exit, "level": t.level, "stop": t.stop,
                   "why": KINDS[t.kind][1 if t.side > 0 else 2]} for t in [*desk.done, *desk.open.values()] if t.market == market]
        x = c.seen()
        return {"market": market, "day": self.today.isoformat(), "open_ts": t0, "price": [r[3] for r in rows], "high": [r[1] for r in rows], "low": [r[2] for r in rows], "balance": [round(b, 4) for b in self.line[market]],
                "yesterday": c.close if not c.split else None, "open": c.open, "above": x["above"], "below": x["below"], "turns": [{**t, "ts": at(t["minute"])} for t in x["turns"]], "trades": trades}
