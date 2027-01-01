"""Collects the newest prices every evening and then lets both strategies learn from them, next to the engine."""

from __future__ import annotations

import asyncio
import errno
import json
import shutil
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from ..clock import is_trading_day, ny_datetime, previous_trading_day, session
from ..study import PriceStudy
from . import trend
from .minutes import Minutes
from .moments import Moments
from .prices import Prices
from .replay import day_rules

READY_S = 45 * 60  # after the close all prices of the day are final enough
BEFORE_S = 35 * 60  # before the close the choice of the evening needs the memory
AFTER_S = 5 * 60
SECONDS = 4 * 3600  # for trying changes each night
NEW_NAMES_DAYS = 7
ROOM = 400 * 1024 * 1024  # what loading everything once needs on the disk


class Nightly(PriceStudy):
    name = "plays"
    module = "yaniv.plays.learn"
    collecting = "Loading the newest prices"

    def __init__(self, *args: Any, **more: Any):
        super().__init__(*args, **more)
        self.prices = Prices(self.folder / "days", self.alpaca, self._tell)
        self.minutes = Minutes(self.folder / "minutes", self.alpaca, self._tell)
        self.moments = Moments(self.folder / "moments", self.alpaca, self._tell)
        self._report: tuple[float, dict[str, Any]] | None = None

    def _tell(self, step: str, share: float) -> None:
        self.progress = {"step": step, "done": round(share * 100), "total": 100}

    def evening(self) -> date:
        """The last trading day whose prices are final."""
        now = self.now()
        d = ny_datetime(now).date()
        return d if is_trading_day(d) and now > session(d).close_ts + READY_S else previous_trading_day(d)

    def night(self) -> str:
        """The evening, and on days without trading the day itself, because there is always more to try."""
        d = ny_datetime(self.now()).date()
        return (d if not is_trading_day(d) else self.evening()).isoformat()

    def busy_time(self) -> bool:
        """Around the close the strategies themselves need the machine."""
        now = self.now()
        d = ny_datetime(now).date()
        return is_trading_day(d) and session(d).close_ts - BEFORE_S < now < session(d).close_ts + AFTER_S

    def waits_for(self) -> dict[str, Any] | None:
        if no := self.cannot():
            return no
        if self.busy_time():
            return {"close": True}
        if (self.repo.get(self.name) or {}).get("night") == self.night() and (day_rules(self.folder) or {}).get("leave") == trend.LAST:  # older results end the day at another time
            return {"next": True}
        return None

    async def collect(self) -> None:
        until, newest = self.evening(), await asyncio.to_thread(self.prices.newest)
        if newest is None:
            if not self.prices.waiting():
                self.folder.mkdir(parents=True, exist_ok=True)
                if shutil.disk_usage(self.folder).free < ROOM and not (self.prices.folder / "parts").exists():
                    raise OSError(errno.ENOSPC, "no room for ten years of prices")
                await self.prices.load_all(until)
        elif newest < until:
            seen = self.repo.get("plays_names")
            look = not seen or date.fromisoformat(seen) + timedelta(days=NEW_NAMES_DAYS) <= until
            await self.prices.add_days(until, look)
            if look:
                await asyncio.to_thread(self.repo.set, "plays_names", until.isoformat())
        await self.minutes.collect(until)
        if not self.prices.waiting():  # the first time they are sorted by the learning, and these follow on the next evening
            await self.moments.collect(self.prices, until)

    def enough(self) -> bool:
        return (self.prices.waiting() or self.prices.newest() is not None) and self.minutes.newest() is not None

    def job(self) -> dict[str, Any]:
        doc = {"seconds": SECONDS, "night": self.night()}
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / "job.json").write_text(json.dumps(doc))
        return doc

    def save(self, result: dict[str, Any]) -> int:
        self.repo.set(self.name, {**result, "night": json.loads((self.folder / "job.json").read_text())["night"], "at": int(time.time())})
        return 0

    def look(self) -> dict[str, Any]:
        """How far everything is, for whoever looks for a problem."""
        newest = self.prices.newest(), self.minutes.newest()
        return {**self.view(), "evening": self.evening().isoformat(), "prices_until": newest[0] and newest[0].isoformat(), "minutes_until": newest[1] and newest[1].isoformat(),
                "parts": len(list((self.prices.folder / "parts").glob("*.npz"))), "minute_files": len(list(self.minutes.folder.glob("*.npz")))}

    def report(self) -> dict[str, Any] | None:
        """What the learning wrote down last, also while it goes on."""
        path: Path = self.folder / "report.json"
        try:
            at = path.stat().st_mtime
            if not self._report or self._report[0] != at:
                self._report = (at, json.loads(path.read_text()))
        except (OSError, ValueError):
            return self._report and self._report[1]
        return self._report[1]


def in_words(before: dict[str, Any] | None, now: dict[str, Any] | None) -> str | None:
    """What a night changed, if it changed anything."""
    said = []
    for play, name in (("night", "night strategy"), ("day", "day strategy")):
        old, new = (r[play]["lab"]["changes"] if r else [] for r in (before, now))
        for c in new[:max(0, len(new) - len(old))]:
            if c["what"] != "dropped":
                said.append(f"The {name} now {'goes back to: ' if c['what'] == 'back' else ''}{c['words']}. On {c['days']} new days that was ahead.")
    return " ".join(said) or None
