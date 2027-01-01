"""The ways of deciding in Mock, the model with its two strategies, the chart reader and the live model: what they do now, how they did, and replays of past days."""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import date, time, timedelta
from typing import Annotated, Any, Literal

from fastapi import FastAPI, Query, Response
from pydantic import BaseModel, Field

from ..clock import ny_today, ny_ts
from ..live import EngineError, LiveEngine
from ..plays import chart_replay, records, replay, show
from ..plays.account import summary
from ..plays.chart_bars import Record
from ..plays.chart_replay import CHARTS, LIVE_MODEL, Way
from ..plays.charts import STYLE
from ..plays.live_model import LIVE
from ..plays.runner import MONEY
from ..store.repo import Repo

ONE = threading.Lock()  # a replay of all years needs memory, so there is one at a time
LEAST, MOST = 1_000.0, 1_000_000.0
Money = Annotated[float, Query(ge=LEAST, le=MOST, allow_inf_nan=False)]


class MoneyIn(BaseModel):
    money: float = Field(ge=LEAST, le=MOST, allow_inf_nan=False)


class SwitchIn(BaseModel):
    on: bool


class BrainIn(BaseModel):
    brain: Literal["model", "live", "charts"]


def saved(repo: Repo, start: date | None, counts: str | None, pot: float, plays: dict[str, tuple[str, dict[str, Any]]]) -> tuple[show.Parts, float]:
    """The saved days and trades since the money was set, and the money before them. A night belongs to the day on which it is sold.
    `plays` has for each part under what it is saved, and its state."""
    out: show.Parts = {}
    first = max((d for d in (start, counts and date.fromisoformat(counts)) if d), default=None)
    for play, (mode, state) in plays.items():
        days = repo.daily(mode, first)
        trades = [t for t in repo.trades(mode, first and first - timedelta(days=7)) if not first or t["exit_ts"] >= _midnight(first)]
        if play != "night" and state["day"] and state["last"] != state["day"] and state["done"]:  # today is not over
            today = date.fromisoformat(state["day"])
            if not first or today >= first:
                days.append(summary(today, state["start"], [t for t in trades if t["id"] in state["done"]]))
        out[play] = [{**d, "day": d["day"].isoformat()} for d in days], sorted(trades, key=lambda t: t["exit_ts"])
    return out, round(pot - sum(d["net"] for days, _ in out.values() for d in days), 2)


def add_plays(api: FastAPI, engine: LiveEngine, repo: Repo, me: Any) -> None:
    folder = engine.nightly.folder

    def learning() -> dict[str, Any]:
        v = {**engine.nightly.view(), "result": None}
        if not v["running"] and not v["waits_for"] and engine.runs.busy():
            v["waits_for"] = {"test": True}  # one small server does one thing at a time
        return v

    def mock(start: date | None) -> tuple[show.Parts, float]:
        return saved(repo, start, engine.plays.pot["counts"], engine.plays.money, {"night": ("night", engine.plays.night), "day": ("day", engine.plays.day)})

    @api.get("/plays")
    def now(_: Any = me) -> dict:
        return {**engine.plays.view(), "delay_s": engine.delay_s, "five_minutes": engine.five_minutes, "brain": engine.brain, "styles": [STYLE], "by": "lean", "brains": ["model", STYLE, LIVE], "learning": learning(), "report": engine.nightly.report()}

    @api.get("/plays/results")
    def results(start: date | None = None, _: Any = me) -> dict:
        return show.panel(*mock(start), replay.fund(folder))

    @api.get("/plays/log")
    def log(_: Any = me) -> Response:
        parts, money = mock(None)
        notes = [m["r"] for m in engine.log if m["t"] == "note"]
        text = show.log_text("Mock log of both strategies", {"now": engine.plays.view()}, parts, money, notes, engine.nightly.report())
        return _file(text, "mock-log.txt")

    @api.post("/plays/brain")
    def use(body: BrainIn, who: Any = me) -> dict:
        with engine.changing:
            repo.set("play:brain", body.brain)
            engine.brain = body.brain
            repo.audit(who, "way of deciding chosen", {"brain": body.brain})
        return {"ok": True}

    @api.post("/plays/money")
    def set_money(body: MoneyIn, who: Any = me) -> dict:
        with engine.changing:
            engine._on_loop(lambda: engine.plays.set_money(body.money))
            engine._plays_say("day", f"The money of the model was set to {body.money:,.0f} dollars. It starts again from there.", False)
            repo.audit(who, "pretend money of both strategies set", {"money": body.money})
        return {"ok": True}

    @api.post("/five-minutes")
    def five_minutes(body: SwitchIn, who: Any = me) -> dict:
        with engine.changing:
            engine.use_five_minutes(body.on, who)
        return {"ok": True}

    @api.get("/plays/test/options")
    def options(_: Any = me) -> dict:
        span = replay.span(folder)
        return {"from": span and span[0], "to": span and span[1], "money": MONEY, "learning": learning()}

    def again(start: date, end: date, money: float, doubled: bool) -> show.Parts:
        span = replay.span(folder)
        if not span:
            raise EngineError("Both strategies are still learning from past prices. The test is ready when that is done.")
        if start > end:
            raise EngineError("The first day must be before the last one.")
        if end < span[0] or start > min(span[1], ny_today()):
            raise EngineError(f"There are results from {span[0]} to {span[1]}. Choose days in between.")
        with ONE, engine.nightly.quiet():  # next to the learning it took a minute
            parts = replay.run(folder, start, end, money, repo.fees(), doubled)
        return {p: ([{**d, "day": d["day"].isoformat()} for d in days], trades) for p, (days, trades) in parts.items()}

    @api.get("/plays/test")
    def test(start: date, end: date, money: Money = MONEY, doubled: bool = False, _: Any = me) -> dict:
        parts = again(start, end, money, doubled)
        if not any(days for days, _ in parts.values()):
            raise EngineError("There was no trading on these days.")
        return show.panel(parts, money, replay.fund(folder))

    @api.get("/plays/test/log")
    def test_log(start: date, end: date, money: Money = MONEY, doubled: bool = False, _: Any = me) -> Response:
        parts = again(start, end, money, doubled)
        facts = {"from": start, "to": end, "money that both share": money, "costs": "doubled" if doubled else "normal", "note": "Each year was decided by a model that knew only the years before it."}
        return _file(show.log_text("Test log of both strategies", facts, parts, money, [], engine.nightly.report()), f"test-{start}-{end}.txt")


def add_charts(api: FastAPI, engine: LiveEngine, repo: Repo, me: Any) -> None:
    """The chart reader and the live model. They follow the same charts, and each has screens of its own."""
    study, charts = engine.chart_study, engine.charts
    _add_way(api, engine, repo, me, "/charts", CHARTS, study.record, charts.view, show.CHARTS, "The rules were chosen by looking at 2016 to 2022.")
    _add_way(api, engine, repo, me, "/live-model", LIVE_MODEL, study.live, charts.view_live, show.LIVE_ABOUT, "Each year was decided by a model that knew only the years before it.")


def _add_way(api: FastAPI, engine: LiveEngine, repo: Repo, me: Any, at: str, way: Way, record: Record, view: Callable[[], dict[str, Any]], about: str, note: str) -> None:
    study, charts, fund, key, book = engine.chart_study, engine.charts, engine.nightly.folder, way.key, engine.charts.books[way.key]
    name = way.name.lower()

    def mock(start: date | None) -> tuple[show.Parts, float]:
        return saved(repo, start, book.state["counts"], book.money, {"night": (book.purse.mode, book.purse.state), key: (key, book.state)})

    @api.get(at)
    def now(_: Any = me) -> dict:
        return {**view(), "delay_s": engine.delay_s}

    @api.get(f"{at}/of/{{market}}")
    def chart(market: str, _: Any = me) -> dict:
        """One chart of today. Empty before the first prices of the day."""
        return charts.chart(market, key) or {}

    @api.get(f"{at}/results")
    def results(start: date | None = None, _: Any = me) -> dict:
        return show.panel(*mock(start), replay.fund(fund))

    @api.get(f"{at}/log")
    def log(_: Any = me) -> Response:
        parts, money = mock(None)
        notes = [m["r"] for m in engine.log if m["t"] == "note"]
        return _file(show.log_text(f"Mock log of {name}", {"now": view()}, parts, money, notes, about=about), f"mock-log-{key}.txt")

    @api.post(f"{at}/money")
    def set_money(body: MoneyIn, who: Any = me) -> dict:
        with engine.changing:
            engine._on_loop(lambda: book.set_money(body.money))
            engine._plays_say(key, f"The money of {name} was set to {body.money:,.0f} dollars. It starts again from there.", False)
            repo.audit(who, f"pretend money of {name} set", {"money": body.money})
        return {"ok": True}

    @api.get(f"{at}/test/options")
    def options(_: Any = me) -> dict:
        span = record.span()
        v = {**study.view(), "result": None}
        if not v["running"] and not v["waits_for"] and engine.runs.busy():
            v["waits_for"] = {"test": True}
        return {"from": span and span[0], "to": span and span[1], "money": MONEY, "styles": [key], "by": way.signal, "learning": v}

    def again(start: date, end: date, money: float, doubled: bool) -> show.Parts:
        span = record.span()
        if not span:
            raise EngineError("The charts of the past are still being loaded and read. The test is ready when that is done.")
        if start > end:
            raise EngineError("The first day must be before the last one.")
        if end < span[0] or start > span[1]:
            raise EngineError(f"There are charts from {span[0]} to {span[1]}. Choose days in between.")
        with ONE, engine.nightly.quiet():
            parts = chart_replay.run(record, max(start, span[0]), min(end, span[1]), money, repo.fees(), doubled, fund, way)
        return {p: ([{**d, "day": d["day"].isoformat()} for d in days], trades) for p, (days, trades) in parts.items()}

    @api.get(f"{at}/test")
    def test(start: date, end: date, money: Money = MONEY, doubled: bool = False, _: Any = me) -> dict:
        parts = again(start, end, money, doubled)
        if not parts[key][0]:
            raise EngineError("There was no trading on these days.")
        return show.panel(parts, money, replay.fund(fund))

    @api.get(f"{at}/test/log")
    def test_log(start: date, end: date, money: Money = MONEY, doubled: bool = False, _: Any = me) -> Response:
        facts = {"from": start, "to": end, "money": money, "costs": "doubled" if doubled else "normal", "note": f"Every minute was decided with only the minutes before it. {note}"}
        return _file(show.log_text(f"Test log of {name}", facts, again(start, end, money, doubled), money, [], about=about), f"test-{key}-{start}-{end}.txt")


def add_records(api: FastAPI, engine: LiveEngine, repo: Repo, me: Any) -> None:
    nasdaq = records.Nasdaq(engine.plays, engine.charts)

    @api.get("/mock/days")
    def days(_: Any = me) -> dict:
        return records.days(repo, engine.plays, engine.charts, nasdaq)

    @api.get("/mock/days/{day}")
    def one(day: date, pot: Literal["model", "live", "charts", "rush", "many", "older"] = "model", _: Any = me) -> dict:
        return records.of_day(repo, engine.plays, engine.charts, day, pot)

    @api.get("/mock/trades.csv")
    def trades(_: Any = me) -> Response:
        return Response("\ufeff" + records.as_table(repo, nasdaq), media_type="text/csv; charset=utf-8", headers={"content-disposition": 'attachment; filename="mock-trades.csv"'})


def _midnight(d: date) -> int:
    return ny_ts(d, time(0))


def _file(text: str, name: str) -> Response:
    return Response(text, media_type="text/plain; charset=utf-8", headers={"content-disposition": f'attachment; filename="{name}"'})
