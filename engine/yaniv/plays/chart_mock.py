"""The chart reader in Mock. It has pretend money of its own, so that it can be compared with the model on the same days.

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
from .chart_bars import WARM, Bars, Rows, days_before, fresh, grid
from .chart_replay import of_trade
from .charts import AGREE, END, FIRST, KINDS, MINUTES, PLACES, Desk, day
from .minutes import iso
from .runner import MONEY, Loop, StartedAgain, first_day

STATE = "play:charts"
EARLY_S = 3600  # before the open it reads the days before
SETTLED_S = 5  # after a minute ends, until its prices are complete
PATIENCE = 5  # minutes that a chart may be late with its first trade
OVER = END + 2  # by then everything is closed


def fresh_state() -> dict[str, Any]:
    return {"began": MONEY, "counts": None, "made": 0.0, "since": None, "day": None, "start": MONEY, "before": 0.0, "done": [], "stop": None, "last": None}


class ChartMock(Loop):
    def __init__(self, repo: Repo, folder: Path, alpaca: AlpacaHistory | None, now: Callable[[], float], tell: Callable[[str, str, bool], None], killed: Callable[[], bool] = lambda: False):
        self.repo, self.alpaca, self.now, self.tell, self.killed = repo, alpaca, now, tell, killed
        self.bars = Bars(folder / "bars", alpaca)
        self.on = lambda: True
        self.state: dict[str, Any] = repo.get(STATE) or fresh_state()
        self.desk: Desk | None = None  # with all days before `today` read
        self.today: date | None = None
        self.rows: dict[str, Rows] = {}  # the minutes of today
        self.line: dict[str, list[float]] = {}  # the balance point after each of them
        self.seen = 0  # minutes that were decided on
        self.unsaved = False
        self.took: deque[float] = deque(maxlen=MINUTES)  # milliseconds for each decision
        self.asked_ms: float | None = None  # how long Alpaca took to answer the last time
        self.fees = FeeTable(repo.fees())
        self._turn = 0  # rises when the money is set

    @property
    def money(self) -> float:
        return round(self.state["began"] + self.state["made"], 2)

    async def step(self) -> None:
        now = self.now()
        today = ny_datetime(now).date()
        s = self.state
        if s["day"] and s["last"] != s["day"] and s["day"] != today.isoformat():
            today = date.fromisoformat(s["day"])  # the engine was off when that day ended, so it is ended first
        if not is_trading_day(today) or (at := session(today)).is_early_close or now < at.open_ts - EARLY_S:
            return
        with contextlib.suppress(StartedAgain):
            await self._ready(today)
            if now >= at.open_ts + 60 + SETTLED_S and (self.seen < MINUTES or self.unsaved):
                await self._go_on(today, at, now)

    async def _ready(self, today: date) -> None:
        """Read the days before today."""
        if self.today == today:
            return
        self.today = None
        past = await self.bars.of_days(days_before(today, WARM))
        if len(past) < WARM or any(len(charts) < len(self.bars.markets) / 2 for charts in past.values()):
            raise ConnectionError("too few past days")

        def read() -> Desk:
            desk = fresh(self.bars.markets)
            for charts in past.values():
                day(desk, charts)
            return desk

        self.desk = await asyncio.to_thread(read)
        self.took.clear()
        self.rows, self.line, self.seen, self.today, self.unsaved = {}, {}, 0, today, False

    async def _go_on(self, today: date, at: Session, now: float) -> None:
        """Every minute that ended since the last look."""
        assert self.alpaca and self.desk
        state = dict(self.state)
        if state["day"] != today.isoformat():
            state |= {"day": today.isoformat(), "done": [], "stop": None, "start": self.money, "before": state["made"], "since": state["since"] or today.isoformat()}
        until = min(MINUTES, int(now - SETTLED_S - at.open_ts) // 60)
        if until > self.seen:
            turn, t0 = self._turn, time.perf_counter()
            got = await self.alpaca.bars(self.bars.markets, "1Min", iso(at.open_ts + self.seen * 60), iso(at.open_ts + until * 60 - 1))
            self.asked_ms = (time.perf_counter() - t0) * 1000
            if turn != self._turn:
                raise StartedAgain
            new = {m: grid(got[m], at.open_ts, self.seen, until, self.rows[m][-1][3] if self.rows else None) for m in self.rows or self.bars.markets}
            if not self.rows:
                new = {m: x for m, x in new.items() if x}
                if not new or (len(new) < len(self.bars.markets) and until <= PATIENCE):
                    return
                self.desk.begin({m: x[0][0] for m, x in new.items()})
            if self.killed() and state["stop"] is None and self.seen < OVER:
                state["stop"] = until - 1  # what is held is closed at the next price
            self.unsaved = True
            for i in range(until - self.seen):
                self._decide({m: x[i] for m, x in new.items()}, state["stop"])
        if self.unsaved:
            await self._book(today, state)
            self.unsaved = False

    def _decide(self, bars: dict[str, tuple[float, ...]], stop: int | None) -> None:
        """One finished minute. This is all that happens between the price and the decision."""
        desk = self.desk
        assert desk
        t0 = time.perf_counter()
        if stop is not None and self.seen >= stop:
            desk.stopped = True
        desk.add(self.seen, bars)
        self.took.append((time.perf_counter() - t0) * 1000)
        for m, r in bars.items():
            self.rows.setdefault(m, []).append(r)
            self.line.setdefault(m, []).append(desk.charts[m].balance)
        self.seen += 1

    async def _book(self, today: date, state: dict[str, Any]) -> None:
        """Save what was closed, and after the last trade the day."""
        assert self.desk
        if state["last"] == today.isoformat():  # it was over already, and is only read again after a restart
            return
        self.fees = FeeTable(self.repo.fees())
        trades = [x for t in self.desk.done if (x := of_trade(today, t.market, t.side, t.kind, t.enter, t.leave or 0, t.entry, t.exit or 0.0, t.why, t.agree, state["start"], self.fees))]
        new = [t for t in trades if t["id"] not in state["done"]]
        over = self.seen >= OVER
        state["done"] = [t["id"] for t in trades]
        state["made"] = round(state["before"] + sum(t["net"] for t in trades), 2)
        batch: list[tuple[str, dict[str, Any]]] = [("trade", t) for t in new]
        line = summary(today, state["start"], trades)
        if over:
            state["last"] = today.isoformat()
            batch.append(("day", dict(line)))
        turn = self._turn
        if new or over or state != self.state:
            await asyncio.to_thread(self.repo.save_batch, "charts", [*batch, ("state", {"key": STATE, "value": state})])
        if turn != self._turn:
            self.repo.set(STATE, self.state)
            raise StartedAgain
        self.state = state
        for t in new:
            self.tell("charts", f"The chart reader {'sold' if t['side'] == 'long' else 'bought back'} {t['qty']} {t['symbol']}: {t['net']:+,.2f} dollars after costs. {t['exit_text']}.", False)
        if over:
            self.tell("charts", f"The chart reader is done for today: {line['net']:+,.2f} dollars after costs in {len(trades)} trades." if trades else "The chart reader made no trade today. The charts did not agree when something was broken.", True)

    # -- for the screen ------------------------------------------------------------------------------------------------

    def open(self) -> list[dict[str, Any]]:
        if not self.desk or not self.today or not self.rows or self.state["last"] == self.today.isoformat():
            return []
        out = []
        for t in self.desk.open.values():
            price = self.desk.charts[t.market].price
            if x := of_trade(self.today, t.market, t.side, t.kind, t.enter, self.seen, t.entry, price, "end", t.agree, self.state["start"], self.fees):
                out.append({k: x[k] for k in ("symbol", "side", "qty", "entry_ts", "entry_price", "reason")} | {"price": price, "pnl": x["net"], "stop": t.stop, "level": t.level})
        return out

    def made_today(self) -> float:
        d = ny_datetime(self.now()).date().isoformat()
        return round(self.state["made"] - self.state["before"] + sum(x["pnl"] for x in self.open()), 2) if self.state["day"] == d else 0.0

    def view(self) -> dict[str, Any]:
        live = self.today if self.today and self.rows else None
        charts = []
        for m in self.rows if live and self.desk else ():
            c = self.desk.charts[m]
            x = c.seen()
            charts.append({"market": m, **{k: x[k] for k in ("price", "balance", "points", "above", "below")}, "change_pct": round((c.price / c.close - 1) * 100, 2) if c.close and not c.split else None})
        took = list(self.took)
        return {"on": self.alpaca is not None and self.on(), "error": self.error, "money": self.money, "began": self.state["began"], "since": self.state["since"], "today": live and live.isoformat(),
                "over": self.state["last"] is not None and self.state["last"] == self.state["day"], "minutes": self.seen, "agree": self.desk.agree if live and self.desk else None, "needs": AGREE, "places": PLACES, "first": FIRST,
                "open": self.open(), "charts": charts, "markets": list(self.bars.markets),
                "speed": {"usual_ms": round(float(np.median(took)), 3), "slowest_ms": round(max(took), 3), "decisions": len(took), "asked_ms": self.asked_ms and round(self.asked_ms)} if took else None}

    def chart(self, market: str) -> dict[str, Any] | None:
        """One chart of today with everything that was read from it."""
        if not self.desk or not self.today or market not in self.rows:
            return None
        rows, c = self.rows[market], self.desk.charts[market]
        t0 = session(self.today).open_ts
        at = lambda minute: t0 + minute * 60  # noqa: E731
        trades = [{"side": t.side, "enter": at(t.enter), "entry": t.entry, "leave": None if t.leave is None else at(t.leave), "exit": t.exit, "level": t.level, "stop": t.stop,
                   "why": KINDS[t.kind][1 if t.side > 0 else 2]} for t in [*self.desk.done, *self.desk.open.values()] if t.market == market]
        x = c.seen()
        return {"market": market, "day": self.today.isoformat(), "open_ts": t0, "price": [r[3] for r in rows], "high": [r[1] for r in rows], "low": [r[2] for r in rows], "balance": [round(b, 4) for b in self.line[market]],
                "yesterday": c.close if not c.split else None, "above": x["above"], "below": x["below"], "turns": [{**t, "ts": at(t["minute"])} for t in x["turns"]], "trades": trades}

    def set_money(self, money: float) -> None:
        """Start again with other pretend money, from the next whole day on."""
        now = self.now()
        today = ny_datetime(now).date()
        begun, first = first_day(now)
        self.state = {**fresh_state(), "began": money, "start": money, "counts": first.isoformat(), "last": today.isoformat() if begun else self.state["last"], "day": today.isoformat() if begun else None}
        self._turn += 1
        self.repo.set(STATE, self.state)
