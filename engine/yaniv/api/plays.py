"""The two strategies of Mock: what they do now, how they did, what they learn, and replays of past days."""

from __future__ import annotations

import threading
from datetime import date, time, timedelta
from typing import Annotated, Any

from fastapi import FastAPI, Query, Response
from pydantic import BaseModel, Field

from ..clock import ny_today, ny_ts
from ..live import EngineError, LiveEngine
from ..plays import replay, show
from ..plays.account import summary
from ..plays.runner import MONEY
from ..store.repo import Repo

LEAST, MOST = 1_000.0, 1_000_000.0
Money = Annotated[float, Query(ge=LEAST, le=MOST, allow_inf_nan=False)]


class MoneyIn(BaseModel):
    money: float = Field(ge=LEAST, le=MOST, allow_inf_nan=False)


class SwitchIn(BaseModel):
    on: bool


def add_plays(api: FastAPI, engine: LiveEngine, repo: Repo, me: Any) -> None:
    folder = engine.nightly.folder
    one = threading.Lock()  # a replay of all years needs memory, so there is one at a time

    def learning() -> dict[str, Any]:
        v = {**engine.nightly.view(), "result": None}
        if not v["running"] and not v["waits_for"] and engine.runs.busy():
            v["waits_for"] = {"test": True}  # one small server does one thing at a time
        return v

    def mock(start: date | None) -> tuple[show.Parts, float]:
        """The saved days and trades of both since the money was set, and the money before them. A night belongs to the day on which it is sold."""
        out: show.Parts = {}
        counts, pot = engine.plays.pot["counts"], engine.plays.money
        first = max((d for d in (start, counts and date.fromisoformat(counts)) if d), default=None)
        for play, state in (("night", engine.plays.night), ("day", engine.plays.day)):
            days = repo.daily(play, first)
            trades = [t for t in repo.trades(play, first and first - timedelta(days=7)) if not first or t["exit_ts"] >= _midnight(first)]
            if play == "day" and state["day"] and state["last"] != state["day"] and state["done"]:  # today is not over
                today = date.fromisoformat(state["day"])
                if not first or today >= first:
                    days.append(summary(today, state["start"], [t for t in trades if t["id"] in state["done"]]))
            out[play] = [{**d, "day": d["day"].isoformat()} for d in days], sorted(trades, key=lambda t: t["exit_ts"])
        return out, round(pot - sum(d["net"] for days, _ in out.values() for d in days), 2)

    @api.get("/plays")
    def now(_: Any = me) -> dict:
        return {**engine.plays.view(), "delay_s": engine.delay_s, "five_minutes": engine.five_minutes, "learning": learning(), "report": engine.nightly.report()}

    @api.get("/plays/results")
    def results(start: date | None = None, _: Any = me) -> dict:
        return show.panel(*mock(start), replay.fund(folder))

    @api.get("/plays/log")
    def log(_: Any = me) -> Response:
        parts, money = mock(None)
        notes = [m["r"] for m in engine.log if m["t"] == "note"]
        text = show.log_text("Mock log of both strategies", {"now": engine.plays.view()}, parts, money, notes, engine.nightly.report())
        return _file(text, "mock-log.txt")

    @api.post("/plays/money")
    def set_money(body: MoneyIn, who: Any = me) -> dict:
        with engine.changing:
            engine._on_loop(lambda: engine.plays.set_money(body.money))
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
        with one, engine.nightly.quiet():  # next to the learning it took a minute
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


def _midnight(d: date) -> int:
    return ny_ts(d, time(0))


def _file(text: str, name: str) -> Response:
    return Response(text, media_type="text/plain; charset=utf-8", headers={"content-disposition": f'attachment; filename="{name}"'})
